"""The adapter against a real HTTP server, so timeouts and bad bodies are genuine."""

import json
import socket
import threading
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.currency import Currency
from app.provider import ProviderError, float_rates, open_er_api

AS_OF = 1_700_000_000
GOOD = {
    "result": "success",
    "base_code": "USD",
    "time_last_update_unix": AS_OF,
    "rates": {"USD": 1, "EUR": 0.92, "KES": 130, "NGN": 1400.5, "GBP": 0.8},
}


@pytest.fixture
def serve():
    """Return a function that starts a server with the given reply and gives its URL."""
    servers = []

    def start(reply):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                try:
                    reply(self)
                except OSError:
                    pass  # the client gave up first, as the timeout tests intend

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        server.block_on_close = False
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_port}"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def body(content, status=200):
    if isinstance(content, dict):
        content = json.dumps(content)
    data = content if isinstance(content, bytes) else content.encode()

    def reply(handler):
        handler.send_response(status)
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)

    return reply


def fetch(url, timeout=2.0, provider=open_er_api):
    return provider(url, timedelta(seconds=timeout)).fetch()


def with_rate(currency, value):
    return GOOD | {"rates": GOOD["rates"] | {currency: value}}


def test_good_response_is_parsed(serve):
    result = fetch(serve(body(GOOD)))

    assert result.as_of == datetime.fromtimestamp(AS_OF, UTC)
    assert result.usd_rates == {
        Currency.EUR: Decimal("0.92"),
        Currency.KES: Decimal("130"),
        Currency.NGN: Decimal("1400.5"),
    }


DATE = "Tue, 14 Nov 2023 22:13:20 GMT"  # the same moment as AS_OF
FLOAT_RATES = {
    "eur": {"rate": 0.92, "date": DATE},
    "kes": {"rate": "130.5", "date": DATE},
    "ngn": {"rate": 1400, "date": "Wed, 15 Nov 2023 00:00:00 GMT"},
}


def test_backup_response_is_parsed(serve):
    result = fetch(serve(body(FLOAT_RATES)), provider=float_rates)

    assert result.source == "floatrates.com"
    assert result.as_of == datetime.fromtimestamp(AS_OF, UTC)  # the oldest of the three
    assert result.usd_rates == {
        Currency.EUR: Decimal("0.92"),
        Currency.KES: Decimal("130.5"),
        Currency.NGN: Decimal("1400"),
    }


@pytest.mark.parametrize(
    "ngn",
    [
        None,
        "1400",
        {"rate": 1400},
        {"date": DATE},
        {"rate": "abc", "date": DATE},
        {"rate": "NaN", "date": DATE},
        {"rate": "Infinity", "date": DATE},
        {"rate": "-1", "date": DATE},
        {"rate": 0, "date": DATE},
        {"rate": 1400, "date": "yesterday"},
        {"rate": 1400, "date": 5},
    ],
)
def test_invalid_backup_response_is_rejected(serve, ngn):
    url = serve(body(FLOAT_RATES | {"ngn": ngn}))
    with pytest.raises(ProviderError):
        fetch(url, provider=float_rates)


def test_backup_update_time_in_the_future_is_rejected(serve):
    future = {"rate": 1, "date": "Wed, 01 Jan 2098 00:00:00 GMT"}
    url = serve(body(dict.fromkeys(("eur", "kes", "ngn"), future)))
    with pytest.raises(ProviderError, match="future"):
        fetch(url, provider=float_rates)


def test_rates_never_pass_through_float(serve):
    exact = "123456.123456789012"  # more digits than a float can hold
    assert Decimal(float(exact)).quantize(Decimal("1E-12")) != Decimal(exact)

    result = fetch(serve(body(json.dumps(GOOD).replace("1400.5", exact))))

    assert result.usd_rates[Currency.NGN] == Decimal(exact)


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("", id="empty"),
        pytest.param("<html>", id="not-json"),
        pytest.param(b"\xff\xfe\xfa", id="not-text"),
        pytest.param("[]", id="not-an-object"),
        pytest.param(GOOD | {"result": "error"}, id="error-result"),
        pytest.param(GOOD | {"base_code": "EUR"}, id="wrong-base"),
        pytest.param(GOOD | {"rates": None}, id="no-rates"),
        pytest.param(GOOD | {"rates": {"EUR": 1, "KES": 1}}, id="missing-currency"),
        pytest.param(with_rate("NGN", 0), id="zero"),
        pytest.param(with_rate("NGN", -1), id="negative"),
        pytest.param(with_rate("NGN", 1e-13), id="rounds-to-zero"),
        pytest.param(with_rate("NGN", 1e12), id="too-large"),
        pytest.param(with_rate("NGN", "1400"), id="string"),
        pytest.param(with_rate("NGN", True), id="boolean"),
        pytest.param(with_rate("NGN", float("nan")), id="nan"),
        pytest.param(with_rate("NGN", float("inf")), id="infinity"),
        pytest.param(GOOD | {"time_last_update_unix": None}, id="no-time"),
        pytest.param(GOOD | {"time_last_update_unix": 10**20}, id="absurd-time"),
        pytest.param(GOOD | {"time_last_update_unix": 4 * 10**9}, id="future-time"),
    ],
)
def test_invalid_response_is_rejected(serve, content):
    url = serve(body(content))
    with pytest.raises(ProviderError):
        fetch(url)


@pytest.mark.parametrize("status", [302, 404, 429, 500])
def test_error_status_is_rejected_even_with_a_good_body(serve, status):
    url = serve(body(GOOD, status))
    with pytest.raises(ProviderError):
        fetch(url)


def test_provider_down():
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))  # bound but not listening: refuses connections
        with pytest.raises(ProviderError):
            fetch(f"http://127.0.0.1:{unused.getsockname()[1]}")


def silent(handler):
    time.sleep(3)


def trickling(handler):
    handler.send_response(200)
    handler.send_header("Content-Length", "1000")
    handler.end_headers()
    for _ in range(30):
        handler.wfile.write(b" ")
        handler.wfile.flush()
        time.sleep(0.1)


@pytest.mark.parametrize("reply", [silent, trickling])
def test_slow_provider_is_cut_off_at_the_total_timeout(serve, reply):
    url = serve(reply)
    started = time.monotonic()

    with pytest.raises(ProviderError):
        fetch(url, timeout=0.5)

    assert time.monotonic() - started < 1.5
