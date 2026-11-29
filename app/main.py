"""FastAPI application factory for Beacon."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.routes.admin.views import router as admin_router
from app.routes.auth import router as auth_router
from app.routes.cashier.views import router as cashier_router
from app.routes.dashboard_api import router as dashboard_api_router
from app.routes.health import router as health_router
from app.routes.sales_api import router as sales_api_router
from app.routes.simulator import router as simulator_router
from app.routes.webhooks import router as webhooks_router

BASE_DIR = Path(__file__).resolve().parent


def create_app() -> FastAPI:
    """Build and configure the Beacon FastAPI application."""
    application = FastAPI(
        title="Beacon",
        description="Automated Raast QR Payment Confirmation for Multi-Branch Businesses",
        version="0.1.0",
    )
    application.mount(
        "/static",
        StaticFiles(directory=str(BASE_DIR / "static")),
        name="static",
    )
    application.state.templates = Jinja2Templates(
        directory=str(BASE_DIR / "templates")
    )

    application.include_router(health_router)
    application.include_router(auth_router)
    application.include_router(cashier_router)
    application.include_router(admin_router)
    application.include_router(dashboard_api_router)
    application.include_router(webhooks_router)
    application.include_router(sales_api_router)
    application.include_router(simulator_router)
    return application


app = create_app()
