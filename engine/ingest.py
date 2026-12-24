"""Store an email that arrived for one of our inboxes, and record the webhook event."""

import logging

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from engine import storage
from engine.db import SessionLocal
from engine.events import record_event
from engine.models import (
    DUPLICATE_CONSTRAINT,
    Attachment,
    Direction,
    Inbox,
    Message,
    MessageStatus,
    Thread,
    new_id,
)
from engine.parsing import extract_new_text, parse
from engine.serializers import message_dict
from engine.threads import find_thread_id

logger = logging.getLogger(__name__)


def inbox_exists(address: str) -> bool:
    with SessionLocal() as db:
        return db.get(Inbox, address.lower()) is not None


def store_inbound(raw: bytes, inbox_id: str) -> str | None:
    """Save the email in this inbox. Returns its id, or None if it was already stored.

    Files go to storage first and rows commit last, so a crash in between leaves at
    most an unreferenced file, never a row pointing at a missing one.
    """
    parsed = parse(raw)
    message_id = new_id("msg")
    raw_key = f"raw/{inbox_id}/{message_id}.eml"
    storage.put(raw_key, raw, "message/rfc822")
    attachments = []
    for position, att in enumerate(parsed.attachments):
        att_id = new_id("att")
        key = f"attachments/{message_id}/{att_id}"
        storage.put(key, att.data, att.content_type)
        attachments.append(Attachment(
            id=att_id, message_id=message_id, position=position, filename=att.filename,
            content_type=att.content_type, content_disposition=att.disposition,
            size=len(att.data), storage_key=key,
        ))

    try:
        with SessionLocal() as db, db.begin():
            duplicate = db.scalar(select(Message.id).where(
                Message.inbox_id == inbox_id, Message.rfc_message_id == parsed.rfc_message_id
            ))
            if duplicate:
                logger.info("Already stored %s in %s", parsed.rfc_message_id, inbox_id)
                return None
            thread_id = find_thread_id(db, inbox_id, parsed.in_reply_to, parsed.references)
            if thread_id is None:
                thread_id = new_id("thr")
                db.add(Thread(id=thread_id, inbox_id=inbox_id, subject=parsed.subject))
                db.flush()  # no ORM relationship orders the inserts, so the thread goes first
            else:
                db.get(Thread, thread_id).updated_at = func.now()  # latest activity first
            message = Message(
                id=message_id, inbox_id=inbox_id, thread_id=thread_id,
                direction=Direction.INBOUND, status=MessageStatus.RECEIVED,
                rfc_message_id=parsed.rfc_message_id, in_reply_to=parsed.in_reply_to,
                references=parsed.references, from_=parsed.from_, to=parsed.to, cc=parsed.cc,
                reply_to=parsed.reply_to, subject=parsed.subject, text=parsed.text,
                html=parsed.html, extracted_text=extract_new_text(parsed.text),
                headers=parsed.headers, raw_key=raw_key, attachments=attachments,
            )
            db.add(message)
            db.flush()
            delivery_ids = record_event(
                db, "message.received", inbox_id, {"message": message_dict(message)}
            )
    except IntegrityError as exc:
        if getattr(exc.orig.diag, "constraint_name", None) != DUPLICATE_CONSTRAINT:
            raise
        # The same email arrived twice at the same moment; the other copy won.
        logger.info("Already stored %s in %s (concurrent)", parsed.rfc_message_id, inbox_id)
        return None

    from engine.worker import enqueue_deliveries, mirror_to_relay  # avoid an import cycle

    enqueue_deliveries(delivery_ids)
    mirror_to_relay(message_id)
    logger.info("Stored %s in %s (thread %s, %d attachment(s))", message_id, inbox_id,
                thread_id, len(attachments))
    return message_id
