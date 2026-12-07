from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

from app.api.auth import router as auth_router
from app.api.documents import router as documents_router
from app.api.search import router as search_router
from app.api.webhooks import router as webhooks_router
from app.api.ws import router as ws_router
from app.core.config import settings
from app.core.rate_limit import RateLimitHeadersMiddleware

DEMO_PAGE = Path(__file__).parent / "static" / "demo.html"

app = FastAPI(title=settings.APP_NAME, debug=settings.DEBUG)
app.add_middleware(RateLimitHeadersMiddleware)
app.include_router(auth_router)
app.include_router(documents_router)
app.include_router(search_router)
app.include_router(webhooks_router)
app.include_router(ws_router)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/demo", include_in_schema=False)
def demo():
    return FileResponse(DEMO_PAGE)
