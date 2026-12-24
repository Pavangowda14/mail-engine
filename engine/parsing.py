"""Parse a raw email (RFC 5322 + MIME) into the fields we store."""

import re
from dataclasses import dataclass, field
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import formataddr, getaddresses, make_msgid

from engine.config import get_settings

MSG_ID = re.compile(r"<[^<>\s]+>")
# Where a reply's quoted history starts: "On Mon, ... wrote:", Outlook's separator, or "> ".
QUOTE_START = re.compile(
    r"^(On\s.+wrote:\s*$|-{2,}\s*Original Message\s*-{2,}|From:\s.+$|>)", re.IGNORECASE
)


@dataclass
class ParsedAttachment:
    filename: str | None
    content_type: str
    disposition: str
    data: bytes


@dataclass
class ParsedEmail:
    rfc_message_id: str
    in_reply_to: str | None
    references: list[str]
    from_: str
    to: list[str]
    cc: list[str]
    reply_to: list[str]
    subject: str
    text: str
    html: str | None
    headers: dict[str, str]
    attachments: list[ParsedAttachment] = field(default_factory=list)


def _addresses(msg: EmailMessage, name: str) -> list[str]:
    values = [str(v) for v in msg.get_all(name, [])]
    return [formataddr(pair) for pair in getaddresses(values) if pair[1]]


def _ids(value: str | None) -> list[str]:
    return MSG_ID.findall(value or "")


def _body(msg: EmailMessage, subtype: str) -> str | None:
    part = msg.get_body(preferencelist=(subtype,))
    if part is None:
        return None
    try:
        return part.get_content()
    except (LookupError, UnicodeDecodeError):  # unknown or wrong charset
        return part.get_payload(decode=True).decode("utf-8", errors="replace")


def extract_new_text(text: str) -> str:
    """The new part of a reply, without the quoted history below it. A heuristic."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if i > 0 and QUOTE_START.match(line.strip()):
            return "\n".join(lines[:i]).strip()
    return text.strip()


def parse(raw: bytes) -> ParsedEmail:
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    headers: dict[str, str] = {}
    for name, value in msg.items():
        try:
            headers[name] = str(value)
        except Exception:  # noqa: BLE001 -- a malformed header shouldn't lose the whole email
            headers[name] = ""
    message_ids = _ids(headers.get("Message-ID"))
    in_reply_to = _ids(headers.get("In-Reply-To"))
    attachments = [
        ParsedAttachment(
            filename=part.get_filename(),
            content_type=part.get_content_type(),
            disposition=part.get_content_disposition() or "attachment",
            data=part.get_payload(decode=True) or b"",
        )
        for part in msg.iter_attachments()
    ]
    return ParsedEmail(
        # Some senders leave it out; give the email one so threading still works.
        rfc_message_id=message_ids[0] if message_ids else make_msgid(domain=get_settings().mail_domain),
        in_reply_to=in_reply_to[0] if in_reply_to else None,
        references=_ids(headers.get("References")),
        from_=(_addresses(msg, "from") or [""])[0],
        to=_addresses(msg, "to"),
        cc=_addresses(msg, "cc"),
        reply_to=_addresses(msg, "reply-to"),
        subject=headers.get("Subject", ""),
        text=_body(msg, "plain") or "",
        html=_body(msg, "html"),
        headers=headers,
        attachments=attachments,
    )
