from prometheus_client import Counter, Gauge, Histogram

HTTP_REQUESTS = Histogram(
    "fx_http_request_duration_seconds",
    "HTTP request count and latency.",
    ["method", "route", "status"],
)

RATE_REFRESHES = Counter(
    "fx_rate_refreshes_total", "Rate refresh attempts by outcome.", ["outcome"]
)
RATE_SOURCE_ERRORS = Counter(
    "fx_rate_source_errors_total", "Failed fetches by rate source.", ["source"]
)
RATES_AS_OF = Gauge(
    "fx_rates_as_of_timestamp_seconds",
    "When the source last updated the stored rates. 0 until the first refresh works.",
)
QUOTES = Counter(
    "fx_quotes_total", "Quote requests: created, or the error code.", ["outcome"]
)
EXECUTIONS = Counter(
    "fx_executions_total",
    "Execution requests: executed, replayed, or the error code.",
    ["outcome"],
)
