"""API shapes. Field names follow AgentMail's, so clients can switch with little change."""

from engine.models import Attachment, Message


def attachment_dict(att: Attachment) -> dict:
    return {
        "attachment_id": att.id,
        "filename": att.filename,
        "content_type": att.content_type,
        "content_disposition": att.content_disposition,
        "size": att.size,
    }


def message_dict(msg: Message) -> dict:
    return {
        "message_id": msg.id,
        "inbox_id": msg.inbox_id,
        "thread_id": msg.thread_id,
        "direction": msg.direction,
        "status": msg.status,
        "rfc_message_id": msg.rfc_message_id,
        "in_reply_to": msg.in_reply_to,
        "references": msg.references,
        "from": msg.from_,
        "to": msg.to,
        "cc": msg.cc,
        "reply_to": msg.reply_to,
        "subject": msg.subject,
        "text": msg.text,
        "html": msg.html,
        "extracted_text": msg.extracted_text,
        "preview": msg.extracted_text[:200],
        "headers": msg.headers,
        "attachments": [attachment_dict(a) for a in msg.attachments],
        "timestamp": msg.created_at.isoformat(),
    }
