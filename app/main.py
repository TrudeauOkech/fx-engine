from fastapi import FastAPI

from app.correlation import CorrelationMiddleware
from app.errors import register_error_handlers
from app.routes import customers, health

app = FastAPI(title="FX Engine")
app.add_middleware(CorrelationMiddleware)
register_error_handlers(app)
app.include_router(customers.router)
app.include_router(health.router)
