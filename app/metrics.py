from prometheus_client import Counter

RATE_REFRESHES = Counter(
    "fx_rate_refreshes_total", "Rate refresh attempts by outcome.", ["outcome"]
)
QUOTES = Counter(
    "fx_quotes_total", "Quote requests: created, or the error code.", ["outcome"]
)
EXECUTIONS = Counter(
    "fx_executions_total",
    "Execution requests: executed, replayed, or the error code.",
    ["outcome"],
)
