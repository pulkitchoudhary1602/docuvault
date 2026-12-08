import asyncio
import json
import logging
import random
import threading
import time
import uuid
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import or_, select
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.core import metrics
from app.core.config import settings
from app.db.session import SessionLocal
from app.models import WebhookDelivery, WebhookEndpoint
from app.services.webhooks import (
    InvalidWebhookUrlError,
    UnresolvableHostError,
    signature_header,
    validate_webhook_url,
)
from app.tasks.celery_app import celery_app

logger = logging.getLogger(__name__)

USER_AGENT = "DocuVault-Webhooks/1.0"
MAX_ERROR_LENGTH = 500
MAX_RESPONSE_BYTES = 4096

# While an attempt is running, no other worker may start one for this long.
CLAIM_SECONDS = 60
# Longer than CLAIM_SECONDS, or the delivery would still be claimed.
DATABASE_RETRY_SECONDS = 90

DATABASE_ERRORS = (OperationalError, InterfaceError, PoolTimeoutError)


@dataclass
class Attempt:
    number: int  # starts at 1
    url: str
    secret: str
    event_type: str
    payload: dict[str, Any]


@dataclass
class Outcome:
    success: bool = False
    retry: bool = False  # for failures: whether trying again might help
    status_code: int | None = None
    error: str | None = None


# max_retries is only a safety net. WEBHOOK_MAX_ATTEMPTS limits the attempts.
@celery_app.task(
    bind=True, name="deliver_webhook", max_retries=30, ignore_result=True
)
def deliver_webhook(self, delivery_id: str, lease: str | None = None) -> None:
    """Try to send a delivery. If it fails, schedule the next attempt.

    lease is for the sweeper: the next_attempt_at with which it claimed the delivery.
    """
    try:
        delay = attempt_delivery(
            uuid.UUID(delivery_id), lease and datetime.fromisoformat(lease)
        )
    except (*DATABASE_ERRORS, SoftTimeLimitExceeded) as exc:
        logger.warning("Delivery %s: %s, will retry", delivery_id, type(exc).__name__)
        raise self.retry(exc=exc, countdown=DATABASE_RETRY_SECONDS)
    if delay is not None:
        # Everything is saved already, so nothing is lost if this fails.
        raise self.retry(countdown=delay)


def attempt_delivery(
    delivery_id: uuid.UUID, lease: datetime | None = None
) -> float | None:
    """Returns the number of seconds until the next attempt, or None if it's done."""
    attempt = claim_delivery(delivery_id, lease)
    if attempt is None:
        logger.info("Delivery %s: nothing to do, skipping", delivery_id)
        return None
    # No database connection is in use during the request, which may be slow.
    try:
        with metrics.timer(metrics.WEBHOOK_DURATION):
            outcome = send(delivery_id, attempt)
    except SoftTimeLimitExceeded:
        outcome = Outcome(retry=True, error="The attempt took too long")
    return save_outcome(delivery_id, attempt, outcome)


def claim_delivery(
    delivery_id: uuid.UUID, lease: datetime | None = None
) -> Attempt | None:
    """Start an attempt. Returns None if the delivery shouldn't be sent (now).

    The check of next_attempt_at matters because Redis may hand out a task twice,
    especially one with a long delay. The second one finds that it's not its turn.
    A task from the sweeper may start before next_attempt_at, if it's still the lease.
    """
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        row = db.execute(
            select(WebhookDelivery, WebhookEndpoint)
            .join(WebhookEndpoint, WebhookEndpoint.id == WebhookDelivery.endpoint_id)
            .where(
                WebhookDelivery.id == delivery_id,
                WebhookDelivery.status == "pending",
                or_(
                    WebhookDelivery.next_attempt_at.is_(None),
                    WebhookDelivery.next_attempt_at <= now,
                    WebhookDelivery.next_attempt_at == lease,
                ),
                WebhookEndpoint.is_active,
            )
            .with_for_update(of=WebhookDelivery)
        ).one_or_none()
        if row is None:
            return None
        delivery, endpoint = row
        delivery.attempt_count += 1
        delivery.next_attempt_at = now + timedelta(seconds=CLAIM_SECONDS)
        attempt = Attempt(
            number=delivery.attempt_count,
            url=endpoint.url,
            secret=endpoint.secret,
            event_type=delivery.event_type,
            payload=delivery.payload,
        )
        db.commit()
        return attempt


def create_client() -> httpx.AsyncClient:
    # trust_env=False: ignore proxy settings, which would bypass the address check.
    return httpx.AsyncClient(
        timeout=httpx.Timeout(
            settings.WEBHOOK_TIMEOUT_SECONDS,
            connect=settings.WEBHOOK_CONNECT_TIMEOUT_SECONDS,
        ),
        follow_redirects=False,
        trust_env=False,
    )


def send(delivery_id: uuid.UUID, attempt: Attempt) -> Outcome:
    """Never takes much longer than WEBHOOK_TOTAL_TIMEOUT_SECONDS."""
    total = settings.WEBHOOK_TOTAL_TIMEOUT_SECONDS
    deadline = time.monotonic() + total
    try:
        # Check again, because what the hostname points to may have changed.
        addresses = validate_in_time(attempt.url, total)
    except UnresolvableHostError as exc:
        return Outcome(retry=True, error=str(exc))
    except InvalidWebhookUrlError as exc:
        return Outcome(retry=False, error=str(exc))

    try:
        return asyncio.run(post(delivery_id, attempt, addresses[0], deadline))
    except httpx.HTTPError as exc:  # network errors and timeouts
        return Outcome(retry=True, error=f"{type(exc).__name__}: {exc}")
    except TimeoutError:
        error = f"The attempt took longer than {total:g} seconds"
        return Outcome(retry=True, error=error)
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        logger.exception("Delivery %s: unexpected error", delivery_id)
        return Outcome(retry=True, error=f"Unexpected error: {type(exc).__name__}")


def validate_in_time(url: str, seconds: float) -> list[str]:
    """validate_webhook_url() with a time limit, because DNS servers can be slow."""
    future: Future[list[str]] = Future()

    def run() -> None:
        try:
            future.set_result(validate_webhook_url(url))
        except BaseException as exc:
            future.set_exception(exc)

    # A lookup can't be cancelled. If it's too slow, it just ends later, on its own.
    threading.Thread(target=run, daemon=True).start()
    try:
        return future.result(timeout=seconds)
    except TimeoutError as exc:
        raise UnresolvableHostError("Looking up the hostname took too long") from exc


async def post(
    delivery_id: uuid.UUID, attempt: Attempt, address: str, deadline: float
) -> Outcome:
    """Send the request. Raises TimeoutError after the deadline.

    This is async only for the deadline. httpx's own timeouts start again with each byte,
    so a server that sends one now and then could keep us waiting forever.
    """
    url = httpx.URL(attempt.url)
    body = json.dumps(attempt.payload).encode()
    timestamp = int(time.time())
    async with (
        asyncio.timeout(deadline - time.monotonic()),
        create_client() as client,
        client.stream(
            "POST",
            # Connect to the checked address, but ask for the original hostname.
            url.copy_with(host=address),
            extensions={"sni_hostname": url.raw_host.decode("ascii")},
            content=body,
            headers={
                "Host": url.netloc.decode("ascii"),
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
                "X-DocuVault-Event": attempt.event_type,
                "X-DocuVault-Delivery": str(delivery_id),
                "X-DocuVault-Timestamp": str(timestamp),
                "X-DocuVault-Signature": signature_header(
                    attempt.secret, timestamp, body
                ),
            },
        ) as response,
    ):
        # We don't need the response body. Read a little, so that the server can finish
        # sending a normal one. raw: without unpacking, which could make it huge.
        size = 0
        async for chunk in response.aiter_raw():
            size += len(chunk)
            if size >= MAX_RESPONSE_BYTES:
                break
        return outcome_of_status(response.status_code)


def outcome_of_status(code: int) -> Outcome:
    if 200 <= code < 300:
        return Outcome(success=True, status_code=code)
    return Outcome(
        retry=code >= 500 or code in (408, 429),
        status_code=code,
        error=f"The server answered with status {code}",
    )


def save_outcome(
    delivery_id: uuid.UUID, attempt: Attempt, outcome: Outcome
) -> float | None:
    now = datetime.now(timezone.utc)
    delay = None
    with SessionLocal() as db:
        delivery = db.get(WebhookDelivery, delivery_id, with_for_update=True)
        # Deleted, or reset by "redeliver", while the request was running
        if delivery is None or delivery.attempt_count != attempt.number:
            logger.info("Delivery %s: changed meanwhile, skipping", delivery_id)
            return None
        endpoint = db.get(
            WebhookEndpoint, delivery.endpoint_id, with_for_update=True
        )
        delivery.last_status_code = outcome.status_code
        delivery.last_error = outcome.error and outcome.error[:MAX_ERROR_LENGTH]
        delivery.next_attempt_at = None

        if outcome.success:
            result = "success"
            delivery.status = "success"
            delivery.delivered_at = now
            endpoint.consecutive_failures = 0
        elif outcome.retry and attempt.number < settings.WEBHOOK_MAX_ATTEMPTS:
            delay = retry_delay(attempt.number)
            result = f"retrying in {delay:.0f} seconds"
            delivery.next_attempt_at = now + timedelta(seconds=delay)
        else:
            result = "failed"
            delivery.status = "failed"
            count_failure(endpoint)
        db.commit()

    metrics.inc(
        metrics.WEBHOOK_DELIVERIES, outcome=result if delay is None else "retry"
    )
    logger.log(
        logging.INFO if outcome.success else logging.WARNING,
        "Delivery %s: attempt %s: %s (%s)",
        delivery_id, attempt.number, result, outcome.error or outcome.status_code,
    )
    return delay


def retry_delay(attempt_number: int) -> float:
    delays = settings.WEBHOOK_RETRY_DELAYS_SECONDS
    delay = delays[min(attempt_number, len(delays)) - 1]
    # Jitter: spread retries out, so a recovering server isn't hit by all at once.
    return delay * random.uniform(1, 1.2)


def count_failure(endpoint: WebhookEndpoint) -> None:
    endpoint.consecutive_failures += 1
    if (
        endpoint.is_active
        and endpoint.consecutive_failures >= settings.WEBHOOK_DISABLE_AFTER_FAILURES
    ):
        endpoint.is_active = False
        endpoint.disabled_reason = "too many consecutive failures"
        logger.warning("Webhook endpoint %s: disabled", endpoint.id)
