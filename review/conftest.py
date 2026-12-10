"""Runs the code under review from a temporary copy, so planted_bugs/ is never touched."""

import importlib
import logging
import shutil
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from werkzeug.serving import make_server

SOURCE = Path(__file__).parent.parent / "planted_bugs"
MODULES = ("db", "rates", "fx", "app")


@pytest.fixture
def load(tmp_path):
    """Return a function that imports a fresh copy, optionally with code replaced."""

    def start(*patches):
        for name in MODULES:
            shutil.copy(SOURCE / f"{name}.py", tmp_path)
        for name, old, new in patches:
            path = tmp_path / f"{name}.py"
            code = path.read_text()
            assert code.count(old) == 1, f"patch does not match {name}.py: {old}"
            path.write_text(code.replace(old, new))
        sys.path.insert(0, str(tmp_path))
        for name in MODULES:
            sys.modules.pop(name, None)
        app = importlib.import_module("app")
        logging.getLogger("werkzeug").setLevel(logging.ERROR)
        return SimpleNamespace(
            app=app,
            engine=app.engine,
            client=app.app.test_client(),
            db=sys.modules["db"],
            rates=sys.modules["rates"],
        )

    yield start
    sys.path.remove(str(tmp_path))
    for name in MODULES:
        sys.modules.pop(name, None)


@pytest.fixture
def serve():
    """Serve the app over real HTTP on threads, as `python app.py` does."""
    servers = []

    def start(code):
        server = make_server("127.0.0.1", 0, code.app.app, threaded=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_port}"

    yield start
    for server in servers:
        server.shutdown()


@pytest.fixture
def execute_together(serve):
    """Execute one quote from many clients at once and return the responses."""

    def run(url, quote_id, keys):
        barrier = threading.Barrier(len(keys))

        def send(key):
            headers = {"Idempotency-Key": key} if key else {}
            with httpx.Client(base_url=url, timeout=30) as client:
                client.get("/rates")  # connect first, so all requests go together
                barrier.wait(timeout=10)
                return client.post(f"/quotes/{quote_id}/execute", headers=headers)

        with ThreadPoolExecutor(len(keys)) as pool:
            return list(pool.map(send, keys))

    return run
