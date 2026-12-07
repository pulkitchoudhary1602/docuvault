import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from redis import Redis
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.metrics import registry
from app.core.redis import get_broker_redis
from app.db.session import get_db
from app.services.state_metrics import generate_state_metrics

router = APIRouter(include_in_schema=False)


def check_access(request: Request) -> None:
    if not settings.METRICS_ENABLED:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    if not settings.METRICS_TOKEN:
        return
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    # compare_digest: the time it takes doesn't tell how much of the token is right.
    is_valid = hmac.compare_digest(token.encode(), settings.METRICS_TOKEN.encode())
    if scheme.lower() != "bearer" or not is_valid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )


@router.get("/metrics", dependencies=[Depends(check_access)])
def metrics(
    db: Annotated[Session, Depends(get_db)],
    broker: Annotated[Redis, Depends(get_broker_redis)],
):
    body = generate_latest(registry) + generate_state_metrics(db, broker)
    return Response(body, headers={"Content-Type": CONTENT_TYPE_LATEST})
