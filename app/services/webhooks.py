"""The building blocks of webhooks: signatures, URL checks and creating deliveries."""

import hashlib
import hmac
import ipaddress
import secrets
import socket
import time
import uuid
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import WebhookDelivery, WebhookEndpoint

# --- Signatures ---


def generate_secret() -> str:
    return "whsec_" + secrets.token_urlsafe(32)


def sign(secret: str, timestamp: int, body: bytes) -> str:
    """Return the HMAC-SHA256 of "{timestamp}.{body}", in hex."""
    message = f"{timestamp}.".encode() + body
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def signature_header(secret: str, timestamp: int, body: bytes) -> str:
    return f"v1={sign(secret, timestamp, body)}"


def verify_signature(
    secret: str, header: str, timestamp: str | int, body: bytes, tolerance: int
) -> bool:
    """What a receiver runs, to check that a request really is from DocuVault.

    Old timestamps are rejected so that a captured request can't be sent again later.
    """
    try:
        timestamp = int(timestamp)
    except ValueError:
        return False
    if abs(time.time() - timestamp) > tolerance:
        return False
    expected = signature_header(secret, timestamp, body)
    # Unlike ==, this always takes equally long, so timing doesn't help guessing.
    return hmac.compare_digest(expected.encode(), header.encode())


# --- URLs ---
# Users choose where the server sends requests. Without these checks they could make it
# call internal services that they can't reach themselves (an "SSRF" attack).

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

NAT64 = ipaddress.ip_network("64:ff9b::/96")  # IPv6 addresses that contain an IPv4 one


class InvalidWebhookUrlError(Exception):
    """The URL is not allowed. The message says why."""


class UnresolvableHostError(InvalidWebhookUrlError):
    """The hostname can't be looked up. This may be temporary."""


def validate_webhook_url(url: str) -> list[str]:
    """Return the IP addresses of the URL's host, or raise InvalidWebhookUrlError.

    Connect to one of these addresses, not to the hostname. Looking the hostname up
    again could give a different, unchecked address.
    """
    try:
        parsed = httpx.URL(url)
        host = parsed.raw_host.decode("ascii")
    except (httpx.InvalidURL, ValueError) as exc:
        raise InvalidWebhookUrlError("The URL is invalid") from exc

    if settings.WEBHOOK_ALLOW_PRIVATE_NETWORKS:
        if parsed.scheme not in ("http", "https"):
            raise InvalidWebhookUrlError("The URL must start with http:// or https://")
    elif parsed.scheme != "https":
        raise InvalidWebhookUrlError("The URL must start with https://")
    if parsed.userinfo:
        raise InvalidWebhookUrlError("The URL must not contain a username or password")
    if not host:
        raise InvalidWebhookUrlError("The URL must contain a hostname")

    addresses = resolve(host)
    if not settings.WEBHOOK_ALLOW_PRIVATE_NETWORKS and not all(
        is_public(address) for address in addresses
    ):
        raise InvalidWebhookUrlError("The URL must not point to a private network")
    # IPv4 first, because not every network has IPv6.
    return [str(address) for address in sorted(addresses, key=lambda a: a.version)]


def resolve(host: str) -> list[IPAddress]:
    try:
        results = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        addresses = [ipaddress.ip_address(result[4][0]) for result in results]
    except (OSError, ValueError) as exc:  # ValueError includes UnicodeError
        raise UnresolvableHostError("The hostname can't be found") from exc
    if not addresses:
        raise UnresolvableHostError("The hostname can't be found")
    return addresses


def is_public(address: IPAddress) -> bool:
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return is_public(address.ipv4_mapped)
        # Other IPv6 addresses that really lead to an IPv4 address
        if address.sixtofour or address.teredo or address in NAT64:
            return False
    return address.is_global and not (
        address.is_loopback
        or address.is_private
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


# --- Deliveries ---


def new_delivery(endpoint_id: uuid.UUID, event: dict[str, Any]) -> WebhookDelivery:
    return WebhookDelivery(
        id=uuid.uuid4(),
        endpoint_id=endpoint_id,
        event_id=uuid.UUID(event["id"]),
        event_type=event["type"],
        payload=event,
        status="pending",
    )


def create_deliveries_for_event(
    db: Session, user_id: uuid.UUID, event: dict[str, Any]
) -> list[uuid.UUID]:
    """Add a delivery for each endpoint that wants the event. Doesn't commit."""
    endpoints = db.scalars(
        select(WebhookEndpoint).where(
            WebhookEndpoint.owner_id == user_id, WebhookEndpoint.is_active
        )
    )
    deliveries = [
        new_delivery(endpoint.id, event)
        for endpoint in endpoints
        if event["type"] in endpoint.events
    ]
    db.add_all(deliveries)
    return [delivery.id for delivery in deliveries]
