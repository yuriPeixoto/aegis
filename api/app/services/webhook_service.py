from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx

WEBHOOK_TIMEOUT_SECONDS = 10.0
_RESPONSE_EXCERPT_CHARS = 200


@dataclass(frozen=True)
class WebhookDestination:
    """Where a source system receives webhooks, as configured on the source."""

    url: str
    secret: str | None = None
    url_internal: str | None = None


@dataclass(frozen=True)
class WebhookRequest:
    url: str
    body: str
    headers: dict[str, str]


@dataclass(frozen=True)
class DeliveryResult:
    status_code: int | None
    error: str | None
    duration_ms: int

    @property
    def ok(self) -> bool:
        return self.error is None and self.status_code is not None and self.status_code < 400


def build_webhook_request(
    destination: WebhookDestination,
    event_type: str,
    payload: dict[str, Any],
    delivery_id: int | None = None,
) -> WebhookRequest:
    """Body, headers and address of a signed webhook to a source system.

    When ``url_internal`` is set, the request goes to that address (e.g.
    ``http://127.0.0.1/...``) with the ``Host`` header taken from ``url``. This
    bypasses hairpin-NAT issues when Aegis and the source system run on the
    same server.

    ``X-Aegis-Delivery`` carries the outbox event id: delivery is at least once,
    so a receiver can use it to drop a repeated delivery.
    """
    body = json.dumps({"event": event_type, **payload}, default=str)
    headers: dict[str, str] = {"Content-Type": "application/json", "X-Aegis-Event": event_type}
    if delivery_id is not None:
        headers["X-Aegis-Delivery"] = str(delivery_id)
    if destination.url_internal:
        headers["Host"] = urlparse(destination.url).netloc
    if destination.secret:
        signature = hmac.new(destination.secret.encode(), body.encode(), hashlib.sha256)
        headers["X-Aegis-Signature"] = f"sha256={signature.hexdigest()}"
    return WebhookRequest(
        url=destination.url_internal or destination.url, body=body, headers=headers
    )


async def send_webhook(client: httpx.AsyncClient, request: WebhookRequest) -> DeliveryResult:
    """POST one webhook and report what happened. Never raises for delivery errors."""
    started = time.monotonic()
    try:
        response = await client.post(
            request.url,
            content=request.body,
            headers=request.headers,
            timeout=WEBHOOK_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as exc:
        return DeliveryResult(
            status_code=None,
            error=f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__,
            duration_ms=_elapsed_ms(started),
        )

    error = None
    if response.is_error:
        error = f"HTTP {response.status_code}: {response.text[:_RESPONSE_EXCERPT_CHARS]}"
    return DeliveryResult(
        status_code=response.status_code, error=error, duration_ms=_elapsed_ms(started)
    )


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
