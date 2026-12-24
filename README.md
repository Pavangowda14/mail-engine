# Mail Engine

A small self-hosted email engine, built to replace AgentMail for the email agent. It
receives email over SMTP for its own inboxes, groups it into threads, tells your app with
a signed webhook, and sends your replies. The API uses AgentMail's field names, so the
agent can switch between the two with one setting.

It runs entirely on your machine. Outside mail is caught by Mailpit, never really sent.

## How it works

```
sender (script / swaks) ─SMTP─▶ smtp_server :2525 ─▶ Postgres rows + raw .eml in S3
                                                       │ same transaction: webhook rows
                                                       ▼
your app ◀── signed POST ◀── worker (Celery) ◀── queue (Redis)

your app ─▶ POST …/reply ─▶ API :8100 ─▶ queued reply ─▶ worker ─┬─▶ our inbox: stored directly
                                                                  └─▶ anyone else: Mailpit :1025
```

- **Inbound**: unknown recipients are rejected during SMTP (550), so the engine is never an
  open relay. It answers 250 only after the email is stored, and 451 ("try again") if storing
  fails. The same Message-ID arriving twice is stored once.
- **Threading**: In-Reply-To, then References (newest first), otherwise a new thread. The
  subject is never used.
- **Webhooks**: one delivery row per endpoint, written in the same transaction as the email
  (an outbox). The worker POSTs it with `X-Webhook-Id`, `X-Webhook-Timestamp` and
  `X-Webhook-Signature: v1=<hex HMAC-SHA256 of "id.timestamp.body">`, retrying with backoff
  (8 attempts, about 21 minutes). Delivery is at least once, so receivers dedupe on `event_id`.
- **Sending**: replies are built as MIME with Message-ID, In-Reply-To, References and "Re:";
  a new email gets its own thread and no In-Reply-To. Both are stored, then sent by the
  worker. With an `Idempotency-Key` header, a retried request returns the first email instead
  of sending a second one.
- **Sweeper** (every minute): re-enqueues deliveries and emails whose queue message was lost.
- **Mailpit copy** (`MIRROR_INBOUND_TO_RELAY=true`): every received email is also copied to
  Mailpit, so Mailpit shows both sides of a conversation. A local convenience only.

## Run locally

Requires Python 3.12+, [uv](https://docs.astral.sh/uv/) and Docker.

```bash
cp .env.example .env
docker compose up -d     # Postgres 5436, Redis 6381, S3 (SeaweedFS) 9100, Mailpit 1025/8025
uv sync
```

Then, each in its own terminal:

```bash
uv run uvicorn engine.api.main:app --port 8100 --reload                    # API
uv run python -m engine.smtp_server                                         # SMTP on 2525
uv run celery -A engine.worker worker --beat --pool=solo --loglevel=info    # worker
```

API docs: http://localhost:8100/docs. Mailpit: http://localhost:8025. A web inbox for the
engine: [mail-client](../mail-client).

## Try it

```bash
# An inbox, and a webhook to the email agent (keep the returned secret)
curl -X POST localhost:8100/inboxes -H 'content-type: application/json' \
  -d '{"username": "agent", "display_name": "AI Email Assistant"}'
curl -X POST localhost:8100/webhooks -H 'content-type: application/json' \
  -d '{"url": "http://localhost:8000/webhooks/engine", "inbox_ids": ["agent@mail.test"]}'

# Write to it, like a person would
uv run python scripts/send_test_email.py --subject "Hello" --body "What is the capital of France?"
uv run python scripts/send_test_email.py --attach notes.pdf
# or, with swaks: swaks --server localhost:2525 --to agent@mail.test --attach @notes.pdf
```

## API

| Method | Path | |
|---|---|---|
| POST | `/inboxes` | create `<username>@MAIL_DOMAIN` |
| GET | `/inboxes` | list |
| GET | `/inboxes/{inbox_id}/threads` | threads, latest activity first |
| GET | `/inboxes/{inbox_id}/threads/{thread_id}?limit=20` | messages, newest first |
| GET | `/inboxes/{inbox_id}/messages/{message_id}` | one message |
| GET | `/inboxes/{inbox_id}/messages/{message_id}/attachments/{attachment_id}` | metadata and a 15-minute `download_url` |
| POST | `/inboxes/{inbox_id}/messages/{message_id}/reply` | queue a reply (`Idempotency-Key` header) |
| POST | `/inboxes/{inbox_id}/messages/send` | queue a new email in a new thread (`Idempotency-Key` header) |
| POST / GET / DELETE | `/webhooks` | register (returns the secret once), list, disable |

Set `API_KEY` to require `Authorization: Bearer <key>`. Without one the API is open, which is
allowed only when `APP_ENV=local`.

## Layout

```
engine/
  smtp_server.py  inbound SMTP (aiosmtpd)
  parsing.py      raw email -> fields; strips quoted history
  ingest.py       store an inbound email, record its event
  threads.py      which thread an email belongs to
  outbound.py     build, store and send replies
  events.py       webhook outbox and signing
  worker.py       Celery: deliveries, sending, Mailpit copy, sweeper
  storage.py      S3-compatible object storage
  models.py       tables
  api/            FastAPI routes and auth
scripts/
  send_test_email.py
```

## Not yet

- Real mail: a server with port 25 open, a domain with an MX record, STARTTLS, SPF/DKIM/DMARC,
  sending through SES, bounce and complaint handling, spam checks on inbound mail.
- Many customers: an API key per customer, custom domains.
- Alembic migrations, cleanup of orphaned files in storage, an inbox UI.
