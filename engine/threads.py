"""Which thread an email belongs to, from its headers (as mail clients do)."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from engine.models import Message


def find_thread_id(db: Session, inbox_id: str, in_reply_to: str | None,
                   references: list[str]) -> str | None:
    """In-Reply-To first, then References from newest to oldest. None means a new thread.

    The subject isn't used: two unrelated emails called "Question" aren't one conversation.
    """
    candidates = ([in_reply_to] if in_reply_to else []) + list(reversed(references))
    for rfc_id in candidates:
        thread_id = db.scalar(
            select(Message.thread_id).where(
                Message.inbox_id == inbox_id, Message.rfc_message_id == rfc_id
            )
        )
        if thread_id:
            return thread_id
    return None
