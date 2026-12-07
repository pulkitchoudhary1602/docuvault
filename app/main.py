from pathlib import Path

from fastapi import FastAPI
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
from app.core.lifespan import lifespan
from app.core.middleware import add_middleware

DEMO_PAGE = Path(__file__).parent / "static" / "demo.html"

app = FastAPI(title=settings.APP_NAME, debug=settings.DEBUG, lifespan=lifespan)
add_middleware(app)
app.include_router(health_router)
app.include_router(metrics_router)
app.include_router(auth_router)
app.include_router(documents_router)
app.include_router(activity_router)
app.include_router(links_router)
app.include_router(public_links_router)
app.include_router(search_router)
app.include_router(webhooks_router)
app.include_router(ws_router)


@app.get("/demo", include_in_schema=False)
def demo():
    return FileResponse(DEMO_PAGE)
