from fastapi import FastAPI

from app.api.auth import router as auth_router
from app.api.documents import router as documents_router
from app.api.search import router as search_router
from app.core.config import settings
from app.core.rate_limit import RateLimitHeadersMiddleware

app = FastAPI(title=settings.APP_NAME, debug=settings.DEBUG)
app.add_middleware(RateLimitHeadersMiddleware)
app.include_router(auth_router)
app.include_router(documents_router)
app.include_router(search_router)


@app.get("/health")
def health():
    return {"status": "ok"}
