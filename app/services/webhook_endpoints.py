"""Managing webhook endpoints and their deliveries."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import User, WebhookDelivery, WebhookEndpoint
from app.services.events import enqueue_delivery
from app.services.notifications import make_event
from app.services.webhooks import generate_secret, new_delivery, validate_webhook_url

WEBHOOK_TEST = "webhook.test"


class TooManyEndpointsError(Exception):
    """The user has the maximum number of endpoints."""


class EndpointInactiveError(Exception):
    """The endpoint is disabled, so nothing can be sent to it."""


def create_endpoint(
    db: Session, owner_id: uuid.UUID, url: str, events: list[str]
) -> WebhookEndpoint:
    validate_webhook_url(url)
    # Lock the user, so that simultaneous requests can't get past the limit together.
    db.execute(select(User.id).where(User.id == owner_id).with_for_update())
    if len(list_endpoints(db, owner_id)) >= settings.WEBHOOK_MAX_ENDPOINTS_PER_USER:
        raise TooManyEndpointsError

    endpoint = WebhookEndpoint(
        owner_id=owner_id, url=url, secret=generate_secret(), events=events
    )
    db.add(endpoint)
    db.commit()
    db.refresh(endpoint)
    return endpoint


def list_endpoints(db: Session, owner_id: uuid.UUID) -> list[WebhookEndpoint]:
    return list(
        db.scalars(
            select(WebhookEndpoint)
            .where(WebhookEndpoint.owner_id == owner_id)
            .order_by(WebhookEndpoint.created_at, WebhookEndpoint.id)
        )
    )


def get_endpoint(
    db: Session, owner_id: uuid.UUID, endpoint_id: uuid.UUID
) -> WebhookEndpoint | None:
    """Return the endpoint, or None if it doesn't exist or has another owner."""
    return db.scalar(
        select(WebhookEndpoint).where(
            WebhookEndpoint.id == endpoint_id, WebhookEndpoint.owner_id == owner_id
        )
    )


def update_endpoint(
    db: Session,
    endpoint: WebhookEndpoint,
    url: str | None,
    events: list[str] | None,
    is_active: bool | None,
) -> None:
    """Change the values that aren't None."""
    if url is not None:
        validate_webhook_url(url)
        endpoint.url = url
    if events is not None:
        endpoint.events = events
    if is_active is not None:
        if is_active and not endpoint.is_active:  # start again with a clean slate
            endpoint.disabled_reason = None
            endpoint.consecutive_failures = 0
        endpoint.is_active = is_active
    db.commit()
    db.refresh(endpoint)


def rotate_secret(db: Session, endpoint: WebhookEndpoint) -> None:
    endpoint.secret = generate_secret()
    db.commit()
    db.refresh(endpoint)


def delete_endpoint(db: Session, endpoint: WebhookEndpoint) -> None:
    db.delete(endpoint)
    db.commit()


def send_test_event(db: Session, endpoint: WebhookEndpoint) -> uuid.UUID:
    """Queue a test event, and return the delivery's id."""
    if not endpoint.is_active:
        raise EndpointInactiveError
    event = make_event(WEBHOOK_TEST, {"message": "This is a test event from DocuVault"})
    delivery = new_delivery(endpoint.id, event)
    delivery_id = delivery.id
    db.add(delivery)
    db.commit()
    enqueue_delivery(delivery_id)
    return delivery_id


def list_deliveries(
    db: Session, endpoint_id: uuid.UUID, status: str | None, limit: int, offset: int
) -> tuple[list[WebhookDelivery], int]:
    """Return one page of deliveries, newest first, and the total count."""
    conditions = [WebhookDelivery.endpoint_id == endpoint_id]
    if status is not None:
        conditions.append(WebhookDelivery.status == status)
    total = db.scalar(
        select(func.count()).select_from(WebhookDelivery).where(*conditions)
    )
    deliveries = db.scalars(
        select(WebhookDelivery)
        .where(*conditions)
        .order_by(WebhookDelivery.created_at.desc(), WebhookDelivery.id)
        .limit(limit)
        .offset(offset)
    )
    return list(deliveries), total or 0


def get_delivery(
    db: Session, endpoint_id: uuid.UUID, delivery_id: uuid.UUID
) -> WebhookDelivery | None:
    return db.scalar(
        select(WebhookDelivery).where(
            WebhookDelivery.id == delivery_id,
            WebhookDelivery.endpoint_id == endpoint_id,
        )
    )


def redeliver(
    db: Session, endpoint: WebhookEndpoint, delivery: WebhookDelivery
) -> None:
    """Send a delivery again, whatever happened to it before."""
    if not endpoint.is_active:
        raise EndpointInactiveError
    delivery.status = "pending"
    delivery.attempt_count = 0
    delivery.next_attempt_at = None
    delivery.last_status_code = None
    delivery.last_error = None
    delivery.delivered_at = None
    db.commit()
    enqueue_delivery(delivery.id)
