import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.rate_limit import rate_limit
from app.db.session import get_db
from app.models import User, WebhookDelivery, WebhookEndpoint
from app.schemas.webhook import (
    DeliveryDetail,
    DeliveryList,
    DeliveryQueued,
    DeliveryRead,
    DeliveryStatus,
    WebhookCreate,
    WebhookRead,
    WebhookUpdate,
    WebhookWithSecret,
)
from app.services import webhook_endpoints as service
from app.services.webhooks import InvalidWebhookUrlError

router = APIRouter(prefix="/webhooks", tags=["webhooks"])

CurrentUser = Annotated[User, Depends(get_current_user)]
Db = Annotated[Session, Depends(get_db)]


def get_own_endpoint(
    webhook_id: uuid.UUID, user: CurrentUser, db: Db
) -> WebhookEndpoint:
    endpoint = service.get_endpoint(db, user.id, webhook_id)
    if endpoint is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Webhook not found"
        )
    return endpoint


Endpoint = Annotated[WebhookEndpoint, Depends(get_own_endpoint)]


def get_own_delivery(
    delivery_id: uuid.UUID, endpoint: Endpoint, db: Db
) -> WebhookDelivery:
    delivery = service.get_delivery(db, endpoint.id, delivery_id)
    if delivery is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Delivery not found"
        )
    return delivery


Delivery = Annotated[WebhookDelivery, Depends(get_own_delivery)]


def invalid_url(exc: InvalidWebhookUrlError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


def endpoint_inactive() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT, detail="The webhook is not active"
    )


@router.post(
    "",
    response_model=WebhookWithSecret,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit("webhook", "WEBHOOK_RATE_LIMIT", per_user=True))],
)
def create_webhook(data: WebhookCreate, user: CurrentUser, db: Db):
    try:
        return service.create_endpoint(db, user.id, data.url, data.events)
    except InvalidWebhookUrlError as exc:
        raise invalid_url(exc) from exc
    except service.TooManyEndpointsError as exc:
        limit = settings.WEBHOOK_MAX_ENDPOINTS_PER_USER
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"You can't have more than {limit} webhooks",
        ) from exc


@router.get("", response_model=list[WebhookRead])
def list_webhooks(user: CurrentUser, db: Db):
    return service.list_endpoints(db, user.id)


@router.get("/{webhook_id}", response_model=WebhookRead)
def get_webhook(endpoint: Endpoint):
    return endpoint


@router.patch("/{webhook_id}", response_model=WebhookRead)
def update_webhook(data: WebhookUpdate, endpoint: Endpoint, db: Db):
    try:
        service.update_endpoint(db, endpoint, data.url, data.events, data.is_active)
    except InvalidWebhookUrlError as exc:
        raise invalid_url(exc) from exc
    return endpoint


@router.delete("/{webhook_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_webhook(endpoint: Endpoint, db: Db):
    service.delete_endpoint(db, endpoint)


@router.post("/{webhook_id}/rotate-secret", response_model=WebhookWithSecret)
def rotate_secret(endpoint: Endpoint, db: Db):
    service.rotate_secret(db, endpoint)
    return endpoint


@router.post(
    "/{webhook_id}/test",
    response_model=DeliveryQueued,
    status_code=status.HTTP_202_ACCEPTED,
)
def send_test_event(endpoint: Endpoint, db: Db):
    try:
        return DeliveryQueued(delivery_id=service.send_test_event(db, endpoint))
    except service.EndpointInactiveError as exc:
        raise endpoint_inactive() from exc


@router.get("/{webhook_id}/deliveries", response_model=DeliveryList)
def list_deliveries(
    endpoint: Endpoint,
    db: Db,
    status: DeliveryStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    items, total = service.list_deliveries(db, endpoint.id, status, limit, offset)
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/{webhook_id}/deliveries/{delivery_id}", response_model=DeliveryDetail)
def get_delivery(delivery: Delivery):
    return delivery


@router.post(
    "/{webhook_id}/deliveries/{delivery_id}/redeliver",
    response_model=DeliveryRead,
    status_code=status.HTTP_202_ACCEPTED,
)
def redeliver(endpoint: Endpoint, delivery: Delivery, db: Db):
    try:
        service.redeliver(db, endpoint, delivery)
    except service.EndpointInactiveError as exc:
        raise endpoint_inactive() from exc
    return delivery
