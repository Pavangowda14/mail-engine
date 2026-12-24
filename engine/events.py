"""Webhook events: recorded with the change that caused them, delivered by the worker.

This is an outbox: the delivery rows commit in the same transaction as the message, so
an event is never lost (a crash after commit is picked up by the sweeper) and never sent
for a change that rolled back.
"""

import hashlib
import hmac

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from engine.models import WebhookDelivery, WebhookEndpoint, new_id


def record_event(db: Session, event_type: str, inbox_id: str, data: dict) -> list[int]:
    """Add one delivery per subscribed endpoint. Returns their ids, to enqueue after commit."""
    # Postgres picks the subscribers: JSONB "contains" (@>), and an empty inbox list means all.
    endpoints = db.scalars(select(WebhookEndpoint).where(
        WebhookEndpoint.enabled,
        WebhookEndpoint.event_types.contains([event_type]),
        or_(WebhookEndpoint.inbox_ids == [], WebhookEndpoint.inbox_ids.contains([inbox_id])),
    )).all()
    event_id = new_id("evt")
    deliveries = [
        WebhookDelivery(
            endpoint_id=ep.id, event_id=event_id, event_type=event_type,
            payload={"event_id": event_id, "event_type": event_type, **data},
        )
        for ep in endpoints
    ]
    db.add_all(deliveries)
    db.flush()
    return [d.id for d in deliveries]


def sign(secret: str, delivery_id: str, timestamp: str, body: bytes) -> str:
    """HMAC-SHA256 over id.timestamp.body. The timestamp lets receivers reject replays."""
    signed = f"{delivery_id}.{timestamp}.".encode() + body
    return "v1=" + hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
