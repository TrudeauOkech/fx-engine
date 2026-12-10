from prometheus_client import Counter

RATE_REFRESHES = Counter(
    "fx_rate_refreshes_total", "Rate refresh attempts by outcome.", ["outcome"]
)
