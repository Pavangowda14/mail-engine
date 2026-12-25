# Mail Engine

A small self-hosted email engine. It receives email over SMTP for its own inboxes, groups
it into threads, notifies your app with a signed webhook, and sends replies and new emails
through a REST API.

It powers the [AI Email Assistant](https://github.com/Pavangowda14/AI-Email-Assistant), an
agent that answers emails in the same thread.

Everything runs locally. Mail to outside addresses is caught by Mailpit, never really sent.

## Demo

https://github.com/user-attachments/assets/2745fe0e-00fd-4c4f-ba19-968339a9349f

## How it works

```
sender ─SMTP─▶ smtp_server :2525 ─▶ Postgres + raw .eml in S3 ─▶ worker ─▶ webhook to your app

your app ─▶ API :8100 ─▶ queued email ─▶ worker ─┬─▶ one of our inboxes: stored directly
                                                  └─▶ anyone else: Mailpit :1025
```

- **Inbound**: unknown recipients are rejected (550). The engine answers 250 only once the
  email is stored, and 451 ("try again") if something fails. The same email arriving twice
  is stored once.
- **Threading**: by In-Reply-To, then References. The subject is never used.
- **Webhooks**: signed with HMAC-SHA256 (`X-Webhook-Signature: v1=<hex>` over
  `id.timestamp.body`) and retried with backoff. Delivery is at least once, so receivers
  dedupe on `event_id`.
- **Sending**: replies and new emails are stored first, then sent by the worker. An
  `Idempotency-Key` header makes a retried request return the first email instead of
  sending it twice.
- **Sweeper**: every minute, picks up any delivery or email whose queued task was lost.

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

API docs: http://localhost:8100/docs. Mailpit: http://localhost:8025.

## Try it

```bash
# An inbox, and a webhook for it (keep the returned secret)
curl -X POST localhost:8100/inboxes -H 'content-type: application/json' \
  -d '{"username": "agent", "display_name": "Agent"}'
curl -X POST localhost:8100/webhooks -H 'content-type: application/json' \
  -d '{"url": "http://localhost:8000/webhooks/engine", "inbox_ids": ["agent@mail.test"]}'

# Send it an email
uv run python scripts/send_test_email.py --subject "Hello" --body "Hi there"
uv run python scripts/send_test_email.py --attach notes.pdf
```

## API

| Method | Path | |
|---|---|---|
| POST / GET | `/inboxes` | create `<username>@MAIL_DOMAIN`, list |
| GET | `/inboxes/{inbox_id}/threads` | threads, latest first |
| GET | `/inboxes/{inbox_id}/threads/{thread_id}` | messages, newest first |
| GET | `/inboxes/{inbox_id}/messages/{message_id}` | one message |
| GET | `/inboxes/{inbox_id}/messages/{message_id}/attachments/{attachment_id}` | metadata and a 15-minute `download_url` |
| POST | `/inboxes/{inbox_id}/messages/{message_id}/reply` | queue a reply |
| POST | `/inboxes/{inbox_id}/messages/send` | queue a new email |
| POST / GET / DELETE | `/webhooks` | register (returns the secret once), list, disable |

Set `API_KEY` to require `Authorization: Bearer <key>`. Without it the API is open, which is
allowed only when `APP_ENV=local`.

## Layout

```
engine/
  smtp_server.py  inbound SMTP
  parsing.py      raw email -> fields
  ingest.py       store an inbound email
  threads.py      thread matching
  outbound.py     build, store and send emails
  events.py       webhook events and signing
  worker.py       Celery tasks and the sweeper
  storage.py      S3 storage
  models.py       tables
  api/            REST API
scripts/
  send_test_email.py
```
