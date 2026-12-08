from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.responses import FileResponse

from app.api.activity import router as activity_router
from app.api.auth import router as auth_router
from app.api.documents import router as documents_router
from app.api.health import router as health_router
from app.api.links import public_router as public_links_router
from app.api.links import router as links_router
from app.api.metrics import router as metrics_router
from app.api.search import router as search_router
from app.api.webhooks import router as webhooks_router
from app.api.ws import router as ws_router
from app.core.config import settings
from app.core.errors import add_error_handlers
from app.core.lifespan import lifespan
from app.core.middleware import add_middleware
from app.core.request_slots import request_slot

DEMO_PAGE = Path(__file__).parent / "static" / "demo.html"

# These must work even if there are too many requests, and WebSockets last too long to count.
UNLIMITED_ROUTERS = (health_router, metrics_router, ws_router)
ROUTERS = (
    auth_router,
    documents_router,
    activity_router,
    links_router,
    public_links_router,
    search_router,
    webhooks_router,
)


def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.APP_NAME,
        debug=settings.DEBUG,
        lifespan=lifespan,
        # /docs and /redoc need it, so they disappear too.
        openapi_url="/openapi.json" if settings.docs_enabled else None,
    )
    add_middleware(app)
    add_error_handlers(app)
    for router in UNLIMITED_ROUTERS:
        app.include_router(router)
    for router in ROUTERS:
        app.include_router(router, dependencies=[Depends(request_slot)])
    if settings.docs_enabled:
        app.add_api_route("/demo", demo, include_in_schema=False)
    return app


def demo():
    return FileResponse(DEMO_PAGE)


app = create_app()
