"""Outgoing mail (replies and new emails): build the MIME email, store it, and send it
(locally or through the relay)."""

import base64
import binascii
import logging
import smtplib
from email.message import EmailMessage
from email.utils import formataddr, formatdate, getaddresses, make_msgid

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from engine import storage
from engine.config import get_settings
from engine.db import SessionLocal
from engine.ingest import inbox_exists, store_inbound
from engine.models import (
    Attachment,
    Direction,
    IdempotencyKey,
    Inbox,
    Message,
    MessageStatus,
    Thread,
    new_id,
)
from engine.parsing import extract_new_text

logger = logging.getLogger(__name__)


class SendError(ValueError):
    """The request can't be served as sent (a 4xx for the API)."""


class NotFound(SendError):
    pass


def _addr(value: str) -> str:
    return getaddresses([value])[0][1].lower()


def _clean_addresses(values: list[str]) -> list[str]:
    """'Ravi <ravi@x.test>' or 'ravi@x.test' -> one normalized address each; rejects junk."""
    cleaned = []
    for value in values:
        pairs = getaddresses([value])
        if len(pairs) != 1 or "@" not in pairs[0][1] or " " in pairs[0][1]:
            raise SendError(f"{value!r} is not an email address")
        name, address = pairs[0]
        cleaned.append(formataddr((name, address.lower())))
    return cleaned


def _recipients(original: Message, inbox_id: str, reply_all: bool) -> tuple[list[str], list[str]]:
    """To: Reply-To or the sender. Cc (reply all): everyone else on the email, minus us."""
    to = original.reply_to or [original.from_]
    cc: list[str] = []
    if reply_all:
        seen = {inbox_id, *(_addr(a) for a in to)}
        for address in original.to + original.cc:
            if _addr(address) not in seen:
                seen.add(_addr(address))
                cc.append(address)
    return to, cc


def _decode_attachments(files: list[dict]) -> list[tuple[str, str, bytes]]:
    decoded = []
    for f in files:
        try:
            data = base64.b64decode(f["content"], validate=True)
        except (KeyError, binascii.Error) as exc:
            raise SendError(f"attachment {f.get('filename')!r} is not valid base64") from exc
        content_type = f.get("content_type") or "application/octet-stream"
        if "/" not in content_type:
            raise SendError(f"attachment {f.get('filename')!r} has a bad content type")
        decoded.append((f.get("filename") or "attachment", content_type, data))
    return decoded


def _build_mime(sender: str, to: list[str], cc: list[str], subject: str, rfc_id: str,
                in_reply_to: str | None, references: list[str], text: str, html: str | None,
                files: list[tuple[str, str, bytes]]) -> EmailMessage:
    mime = EmailMessage()
    mime["From"] = sender
    mime["To"] = ", ".join(to)
    if cc:
        mime["Cc"] = ", ".join(cc)
    mime["Subject"] = subject
    mime["Date"] = formatdate(localtime=False)
    mime["Message-ID"] = rfc_id
    if in_reply_to:
        # These two headers are what put a reply in the same thread in every mail client.
        mime["In-Reply-To"] = in_reply_to
        mime["References"] = " ".join(references)
    mime.set_content(text)
    if html:
        mime.add_alternative(html, subtype="html")
    for filename, content_type, data in files:
        maintype, subtype = content_type.split("/", 1)
        mime.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return mime


def _store_outbound(db: Session, inbox: Inbox, thread_id: str, to: list[str], cc: list[str],
                    subject: str, text: str, html: str | None,
                    files: list[tuple[str, str, bytes]], in_reply_to: str | None,
                    references: list[str]) -> Message:
    """Build the email and store it as queued: the raw .eml and files, then the rows."""
    rfc_id = make_msgid(domain=get_settings().mail_domain)
    sender = formataddr((inbox.display_name, inbox.id)) if inbox.display_name else inbox.id
    mime = _build_mime(sender, to, cc, subject, rfc_id, in_reply_to, references, text, html,
                       files)

    message_id = new_id("msg")
    raw_key = f"raw/{inbox.id}/{message_id}.eml"
    storage.put(raw_key, mime.as_bytes(), "message/rfc822")
    attachments = []
    for position, (filename, content_type, data) in enumerate(files):
        att_id = new_id("att")
        key = f"attachments/{message_id}/{att_id}"
        storage.put(key, data, content_type)
        attachments.append(Attachment(
            id=att_id, message_id=message_id, position=position, filename=filename,
            content_type=content_type, content_disposition="attachment",
            size=len(data), storage_key=key,
        ))
    message = Message(
        id=message_id, inbox_id=inbox.id, thread_id=thread_id,
        direction=Direction.OUTBOUND, status=MessageStatus.QUEUED,
        rfc_message_id=rfc_id, in_reply_to=in_reply_to, references=references,
        from_=sender, to=to, cc=cc, reply_to=[], subject=subject, text=text, html=html,
        extracted_text=extract_new_text(text), headers={k: str(v) for k, v in mime.items()},
        raw_key=raw_key, attachments=attachments,
    )
    db.add(message)
    db.flush()
    db.refresh(message)  # load server defaults (created_at) while the session is open
    return message


def _enqueue_send(message_id: str) -> None:
    from engine.worker import send_message  # worker imports this module's deliver

    try:
        send_message.delay(message_id)
    except Exception:
        # Stored as queued, so the sweeper sends it.
        logger.exception("Could not enqueue %s; the sweeper will send it", message_id)


def create_reply(inbox_id: str, message_id: str, text: str, html: str | None,
                 files: list[dict], reply_all: bool, idempotency_key: str | None) -> Message:
    """Store the reply as queued and return it; the worker sends it.

    With an idempotency key, a retried request returns the first reply instead of
    sending a second one, even when both requests arrive at once.
    """
    attachments_in = _decode_attachments(files)
    with SessionLocal() as db, db.begin():
        if idempotency_key:
            existing = _claim_key(db, f"{inbox_id}:{idempotency_key}")
            if existing:
                return db.get(Message, existing)
        inbox = db.get(Inbox, inbox_id)
        original = db.get(Message, message_id)
        if inbox is None or original is None or original.inbox_id != inbox_id:
            raise NotFound("message not found")

        to, cc = _recipients(original, inbox_id, reply_all)
        subject = original.subject or ""
        if not subject.lower().startswith("re:"):
            subject = f"Re: {subject}".strip()
        db.get(Thread, original.thread_id).updated_at = func.now()
        reply = _store_outbound(
            db, inbox, original.thread_id, to, cc, subject, text, html, attachments_in,
            in_reply_to=original.rfc_message_id,
            references=[*original.references, original.rfc_message_id],
        )
        if idempotency_key:
            db.get(IdempotencyKey, f"{inbox_id}:{idempotency_key}").message_id = reply.id

    _enqueue_send(reply.id)
    return reply


def create_message(inbox_id: str, to: list[str], cc: list[str], subject: str, text: str,
                   html: str | None, files: list[dict], idempotency_key: str | None) -> Message:
    """A new email (not a reply): its own thread, no In-Reply-To or References.

    Stored as queued and sent by the worker, with the same idempotency rule as replies.
    """
    to, cc = _clean_addresses(to), _clean_addresses(cc)
    if not to:
        raise SendError("at least one recipient is required")
    attachments_in = _decode_attachments(files)
    with SessionLocal() as db, db.begin():
        if idempotency_key:
            existing = _claim_key(db, f"{inbox_id}:{idempotency_key}")
            if existing:
                return db.get(Message, existing)
        inbox = db.get(Inbox, inbox_id)
        if inbox is None:
            raise NotFound("inbox not found")

        thread_id = new_id("thr")
        db.add(Thread(id=thread_id, inbox_id=inbox_id, subject=subject))
        db.flush()  # no ORM relationship orders the inserts, so the thread goes first
        message = _store_outbound(db, inbox, thread_id, to, cc, subject, text, html,
                                  attachments_in, in_reply_to=None, references=[])
        if idempotency_key:
            db.get(IdempotencyKey, f"{inbox_id}:{idempotency_key}").message_id = message.id

    _enqueue_send(message.id)
    return message


def _claim_key(db: Session, key: str) -> str | None:
    """Insert the key, or return the message a previous request created with it.

    A second request with the same key waits on the primary key until the first one
    commits, then sees the conflict. The placeholder is filled in before commit.
    """
    inserted = db.execute(
        insert(IdempotencyKey).values(key=key, message_id=None)
        .on_conflict_do_nothing(index_elements=["key"]).returning(IdempotencyKey.key)
    ).scalar_one_or_none()
    if inserted:
        return None
    return db.get(IdempotencyKey, key).message_id


def deliver(message_id: str) -> None:
    """Send a queued reply to every recipient. Raises on a relay failure (the task retries).

    Recipients at our domain are delivered straight into their inbox; others go to the
    relay (Mailpit locally). Unknown local addresses are dropped, as a real server would
    bounce them.
    """
    settings = get_settings()
    with SessionLocal() as db:
        msg = db.get(Message, message_id)
        if msg is None or msg.status != MessageStatus.QUEUED:
            return
        inbox_id, raw_key = msg.inbox_id, msg.raw_key
        recipients = {_addr(a) for a in msg.to + msg.cc} - {inbox_id, ""}
    raw = storage.get(raw_key)

    local = {r for r in recipients if r.endswith("@" + settings.mail_domain)}
    remote = sorted(recipients - local)
    for address in local:
        if inbox_exists(address):
            store_inbound(raw, address)  # idempotent: a retry finds it already stored
        else:
            logger.warning("No inbox %s; not delivered", address)
    if remote:
        with smtplib.SMTP(settings.relay_host, settings.relay_port, timeout=30) as smtp:
            smtp.sendmail(inbox_id, remote, raw)

    with SessionLocal() as db:
        msg = db.get(Message, message_id)
        msg.status, msg.error = MessageStatus.SENT, None
        db.commit()
    logger.info("Sent %s to %d local and %d remote recipient(s)", message_id, len(local),
                len(remote))
