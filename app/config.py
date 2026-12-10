import os

DEFAULT_DATABASE_URL = "postgresql+psycopg://fx:fx@localhost:5544/fx"


def database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)
