"""REST API: inboxes, messages, threads, attachments, replies and webhook endpoints."""

import secrets
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field, HttpUrl
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from engine import storage
from engine.config import get_settings
from engine.db import SessionLocal
from engine.models import Attachment, Inbox, Message, Thread, WebhookEndpoint, new_id
from engine.outbound import NotFound, SendError, create_message, create_reply
from engine.serializers import attachment_dict, message_dict

from .auth import require_api_key

router = APIRouter(dependencies=[Depends(require_api_key)])

EventType = Literal["message.received"]


class InboxIn(BaseModel):
    username: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")
    display_name: str = ""


class AttachmentIn(BaseModel):
    filename: str
    content_type: str = "application/octet-stream"
    content: str  # base64


class ReplyIn(BaseModel):
    text: str
    html: str | None = None
    attachments: list[AttachmentIn] = []
    reply_all: bool = False


class SendIn(BaseModel):
    to: list[str] = Field(min_length=1)
    cc: list[str] = []
    subject: str = ""
    text: str
    html: str | None = None
    attachments: list[AttachmentIn] = []


class WebhookIn(BaseModel):
    url: HttpUrl
    event_types: list[EventType] = ["message.received"]
    inbox_ids: list[str] = []


def _inbox_message(db: Session, inbox_id: str, message_id: str) -> Message:
    msg = db.get(Message, message_id)
    if msg is None or msg.inbox_id != inbox_id:
        raise HTTPException(404, "Message not found")
    return msg


@router.post("/inboxes", status_code=201, tags=["inboxes"])
def create_inbox(body: InboxIn) -> dict:
    """An inbox is just a row: mail to <username>@MAIL_DOMAIN is accepted from then on."""
    address = f"{body.username}@{get_settings().mail_domain}"
    with SessionLocal() as db:
        if db.get(Inbox, address):
            raise HTTPException(409, "Inbox already exists")
        db.add(Inbox(id=address, display_name=body.display_name))
        db.commit()
    return {"inbox_id": address, "display_name": body.display_name}


@router.get("/inboxes", tags=["inboxes"])
def list_inboxes() -> list[dict]:
    with SessionLocal() as db:
        return [{"inbox_id": i.id, "display_name": i.display_name}
                for i in db.scalars(select(Inbox).order_by(Inbox.created_at))]


@router.get("/inboxes/{inbox_id}/threads", tags=["threads"])
def list_threads(inbox_id: str, limit: int = 20, page_token: int = 0) -> dict:
    """Threads with the latest activity first."""
    limit = max(1, min(limit, 100))
    with SessionLocal() as db:
        threads = db.scalars(
            select(Thread).where(Thread.inbox_id == inbox_id)
            .order_by(Thread.updated_at.desc()).offset(page_token).limit(limit + 1)
        ).all()
        return {
            "threads": [{"thread_id": t.id, "subject": t.subject,
                         "updated_at": t.updated_at.isoformat()} for t in threads[:limit]],
            "next_page_token": str(page_token + limit) if len(threads) > limit else None,
        }


@router.get("/inboxes/{inbox_id}/threads/{thread_id}", tags=["threads"])
def get_thread(inbox_id: str, thread_id: str, limit: int = 20, page_token: int = 0) -> dict:
    """Messages newest first. page_token is an offset: pass next_page_token for older ones."""
    limit = max(1, min(limit, 100))
    with SessionLocal() as db:
        thread = db.get(Thread, thread_id)
        if thread is None or thread.inbox_id != inbox_id:
            raise HTTPException(404, "Thread not found")
        messages = db.scalars(
            select(Message).where(Message.thread_id == thread_id)
            .order_by(Message.created_at.desc()).offset(page_token).limit(limit + 1)
        ).all()
        return {
            "thread_id": thread.id,
            "inbox_id": inbox_id,
            "subject": thread.subject,
            "messages": [message_dict(m) for m in messages[:limit]],
            "next_page_token": str(page_token + limit) if len(messages) > limit else None,
        }


@router.get("/inboxes/{inbox_id}/messages/{message_id}", tags=["messages"])
def get_message(inbox_id: str, message_id: str) -> dict:
    with SessionLocal() as db:
        return message_dict(_inbox_message(db, inbox_id, message_id))


@router.get("/inboxes/{inbox_id}/messages/{message_id}/attachments/{attachment_id}",
            tags=["messages"])
def get_attachment(inbox_id: str, message_id: str, attachment_id: str) -> dict:
    with SessionLocal() as db:
        _inbox_message(db, inbox_id, message_id)
        att = db.get(Attachment, attachment_id)
        if att is None or att.message_id != message_id:
            raise HTTPException(404, "Attachment not found")
    return {**attachment_dict(att),
            "download_url": storage.download_url(att.storage_key, att.filename)}


@router.post("/inboxes/{inbox_id}/messages/{message_id}/reply", status_code=202,
             tags=["messages"])
async def reply(inbox_id: str, message_id: str, body: ReplyIn,
                idempotency_key: str | None = Header(default=None, max_length=255)) -> dict:
    """Queue a reply. 202: it is stored and the worker sends it."""
    try:
        msg = await run_in_threadpool(
            create_reply, inbox_id, message_id, body.text, body.html,
            [a.model_dump() for a in body.attachments], body.reply_all, idempotency_key,
        )
    except NotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except SendError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"message_id": msg.id, "thread_id": msg.thread_id, "status": msg.status}


@router.post("/inboxes/{inbox_id}/messages/send", status_code=202, tags=["messages"])
async def send(inbox_id: str, body: SendIn,
               idempotency_key: str | None = Header(default=None, max_length=255)) -> dict:
    """Queue a new email in a new thread. 202: it is stored and the worker sends it."""
    try:
        msg = await run_in_threadpool(
            create_message, inbox_id, body.to, body.cc, body.subject, body.text, body.html,
            [a.model_dump() for a in body.attachments], idempotency_key,
        )
    except NotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except SendError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"message_id": msg.id, "thread_id": msg.thread_id, "status": msg.status}


@router.post("/webhooks", status_code=201, tags=["webhooks"])
def create_webhook(body: WebhookIn) -> dict:
    """The secret is returned only here: store it on the receiving side."""
    endpoint = WebhookEndpoint(
        id=new_id("wh"), url=str(body.url), secret="whsec_" + secrets.token_urlsafe(32),
        event_types=list(body.event_types), inbox_ids=[i.lower() for i in body.inbox_ids],
    )
    with SessionLocal() as db:
        db.add(endpoint)
        db.commit()
    return {"webhook_id": endpoint.id, "url": endpoint.url, "secret": endpoint.secret,
            "event_types": endpoint.event_types, "inbox_ids": endpoint.inbox_ids}


@router.get("/webhooks", tags=["webhooks"])
def list_webhooks() -> list[dict]:
    with SessionLocal() as db:
        return [{"webhook_id": w.id, "url": w.url, "event_types": w.event_types,
                 "inbox_ids": w.inbox_ids, "enabled": w.enabled}
                for w in db.scalars(select(WebhookEndpoint))]


@router.delete("/webhooks/{webhook_id}", status_code=204, tags=["webhooks"])
def delete_webhook(webhook_id: str) -> None:
    with SessionLocal() as db:
        endpoint = db.get(WebhookEndpoint, webhook_id)
        if endpoint is None:
            raise HTTPException(404, "Webhook not found")
        endpoint.enabled = False  # kept, because its delivery history points at it
        db.commit()
