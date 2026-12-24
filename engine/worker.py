"""Celery worker: webhook deliveries, outbound sending, and a sweeper for lost work.

Run: uv run celery -A engine.worker worker --beat --pool=solo --loglevel=info
"""

import json
import logging
import smtplib
import time
from datetime import UTC, datetime, timedelta

import httpx
from celery import Celery
from celery.signals import worker_ready
from sqlalchemy import select

from engine import storage
from engine.config import get_settings
from engine.db import SessionLocal, create_tables
from engine.events import sign
from engine.models import DeliveryStatus, Message, MessageStatus, WebhookDelivery

logger = logging.getLogger(__name__)

celery_app = Celery("mail_engine", broker=get_settings().redis_url)
celery_app.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    timezone="UTC",
    beat_schedule={"sweep": {"task": "engine.worker.sweep", "schedule": 60.0}},
)

MAX_DELIVERY_ATTEMPTS = 8  # 10 s, 20 s, 40 s ... about 21 minutes in total
MAX_SEND_ATTEMPTS = 5
LOST_AFTER = timedelta(minutes=5)


def _backoff(attempts: int) -> int:
    return min(10 * 2 ** (attempts - 1), 3600)


@worker_ready.connect
def _on_ready(**_: object) -> None:
    create_tables()


def enqueue_deliveries(delivery_ids: list[int]) -> None:
    for delivery_id in delivery_ids:
        try:
            deliver_webhook.delay(delivery_id)
        except Exception:
            # The row is pending in the database; the sweeper will enqueue it.
            logger.exception("Could not enqueue delivery %s", delivery_id)


def mirror_to_relay(message_id: str) -> None:
    """Local convenience: queue a copy of a received email for Mailpit. Never fails the caller."""
    if not get_settings().mirror_inbound_to_relay:
        return
    try:
        mirror_message.delay(message_id)
    except Exception:
        logger.exception("Could not queue the Mailpit copy of %s", message_id)


@celery_app.task(name="engine.worker.deliver_webhook")
def deliver_webhook(delivery_id: int) -> str:
    """POST one event to one endpoint. At least once: receivers dedupe on event_id."""
    with SessionLocal() as db:
        delivery = db.get(WebhookDelivery, delivery_id)
        if delivery is None or delivery.status != DeliveryStatus.PENDING:
            return "skipped"
        url, secret = delivery.endpoint.url, delivery.endpoint.secret
        body = json.dumps(delivery.payload).encode()
    timestamp = str(int(time.time()))
    headers = {
        "Content-Type": "application/json",
        "X-Webhook-Id": str(delivery_id),
        "X-Webhook-Timestamp": timestamp,
        "X-Webhook-Signature": sign(secret, str(delivery_id), timestamp, body),
    }
    try:
        response = httpx.post(url, content=body, headers=headers, timeout=10)
        error = None if response.is_success else f"HTTP {response.status_code}"
    except httpx.HTTPError as exc:
        error = f"{type(exc).__name__}: {exc}"

    with SessionLocal() as db:
        delivery = db.get(WebhookDelivery, delivery_id)
        delivery.attempts += 1
        delivery.last_error = error
        if error is None:
            delivery.status = DeliveryStatus.SUCCEEDED
        elif delivery.attempts >= MAX_DELIVERY_ATTEMPTS:
            delivery.status = DeliveryStatus.FAILED
        else:
            delay = _backoff(delivery.attempts)
            delivery.next_attempt_at = datetime.now(UTC) + timedelta(seconds=delay)
        status, attempts = delivery.status, delivery.attempts
        db.commit()
    if status == DeliveryStatus.PENDING:
        logger.warning("Delivery %s failed (%s); retry %d", delivery_id, error, attempts)
        deliver_webhook.apply_async((delivery_id,), countdown=_backoff(attempts))
    return status


@celery_app.task(name="engine.worker.send_message")
def send_message(message_id: str) -> str:
    from engine.outbound import deliver  # outbound imports this module

    try:
        deliver(message_id)
        return "sent"
    except Exception as exc:
        logger.exception("Sending %s failed", message_id)
        with SessionLocal() as db:
            msg = db.get(Message, message_id)
            msg.send_attempts += 1
            msg.error = f"{type(exc).__name__}: {exc}"[:2000]
            if msg.send_attempts >= MAX_SEND_ATTEMPTS:
                msg.status = MessageStatus.FAILED
            status, attempts = msg.status, msg.send_attempts
            db.commit()
        if status == MessageStatus.QUEUED:
            send_message.apply_async((message_id,), countdown=_backoff(attempts) * 3)
        return "error"


@celery_app.task(name="engine.worker.mirror_message")
def mirror_message(message_id: str) -> None:
    """Send Mailpit a copy of a received email. Best effort: one try, no retries."""
    settings = get_settings()
    with SessionLocal() as db:
        msg = db.get(Message, message_id)
        if msg is None:
            return
        raw_key, inbox_id, sender = msg.raw_key, msg.inbox_id, msg.from_
    try:
        with smtplib.SMTP(settings.relay_host, settings.relay_port, timeout=10) as smtp:
            smtp.sendmail(sender or inbox_id, [inbox_id], storage.get(raw_key))
    except (OSError, smtplib.SMTPException):
        logger.warning("Could not copy %s to the relay", message_id, exc_info=True)


@celery_app.task(name="engine.worker.sweep")
def sweep() -> None:
    """Re-enqueue work whose queue message was lost (a crash between commit and enqueue)."""
    now = datetime.now(UTC)
    cutoff = now - LOST_AFTER
    with SessionLocal() as db:
        deliveries = db.scalars(select(WebhookDelivery).where(
            WebhookDelivery.status == DeliveryStatus.PENDING,
            WebhookDelivery.next_attempt_at < cutoff,
        )).all()
        messages = db.scalars(select(Message).where(
            Message.status == MessageStatus.QUEUED, Message.updated_at < cutoff,
        )).all()
        # Push the clocks forward, so the next sweep doesn't enqueue them again at once.
        for delivery in deliveries:
            delivery.next_attempt_at = now
        for msg in messages:
            msg.updated_at = now
        delivery_ids, message_ids = [d.id for d in deliveries], [m.id for m in messages]
        db.commit()
    enqueue_deliveries(delivery_ids)
    for message_id in message_ids:
        send_message.delay(message_id)
    if delivery_ids or message_ids:
        logger.warning("Sweeper: re-enqueued %d delivery(ies), %d message(s)",
                       len(delivery_ids), len(message_ids))
