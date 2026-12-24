"""Inbound SMTP: accept mail for our inboxes and store it.

Run: uv run python -m engine.smtp_server
"""

import asyncio
import logging

from aiosmtpd.controller import Controller

from engine.config import get_settings
from engine.db import create_tables
from engine.ingest import inbox_exists, store_inbound

logger = logging.getLogger(__name__)


class InboundHandler:
    async def handle_RCPT(self, server, session, envelope, address, rcpt_options):
        # Reject unknown recipients during the SMTP conversation, so the sender's own
        # server bounces it; accepting and dropping it later would lose mail silently.
        # Only our inboxes are accepted, so this is never an open relay.
        try:
            exists = await asyncio.to_thread(inbox_exists, address)
        except Exception:
            # Couldn't check (database down): "try again later", not a 5xx, which would
            # make the sender bounce a valid email.
            logger.exception("Could not look up recipient %s", address)
            return "451 4.3.0 Temporary failure, please retry"
        if not exists:
            return "550 5.1.1 No such mailbox here"
        envelope.rcpt_tos.append(address.lower())
        return "250 OK"

    async def handle_DATA(self, server, session, envelope):
        try:
            for inbox_id in dict.fromkeys(envelope.rcpt_tos):
                await asyncio.to_thread(store_inbound, envelope.content, inbox_id)
        except Exception:
            # 4xx = "try again later": the sending server keeps the email and retries.
            # We answer 250 only once the email is safely stored.
            logger.exception("Could not store an email from %s", envelope.mail_from)
            return "451 4.3.0 Temporary failure, please retry"
        return "250 Message accepted for delivery"


def main() -> None:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    create_tables()
    controller = Controller(
        InboundHandler(), hostname=settings.smtp_host, port=settings.smtp_port,
        data_size_limit=settings.max_message_bytes,
    )
    controller.start()
    logger.info("SMTP listening on %s:%d for *@%s", settings.smtp_host, settings.smtp_port,
                settings.mail_domain)
    try:
        asyncio.run(asyncio.Event().wait())
    except KeyboardInterrupt:
        pass
    finally:
        controller.stop()


if __name__ == "__main__":
    main()
