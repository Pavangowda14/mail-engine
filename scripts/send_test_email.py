"""Send a test email to the engine's SMTP server, like a person writing to the agent.

  uv run python scripts/send_test_email.py --subject "Hello" --body "What is 2+2?"
  uv run python scripts/send_test_email.py --attach report.pdf
  uv run python scripts/send_test_email.py --in-reply-to "<id@mail.test>"   # a follow-up

Same job as swaks, with no install.
"""

import argparse
import mimetypes
import smtplib
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--server", default="localhost:2525")
parser.add_argument("--from", dest="sender", default="Pavan <pavan@example.test>")
parser.add_argument("--to", default="agent@mail.test")
parser.add_argument("--cc", default="")
parser.add_argument("--subject", default="Hello")
parser.add_argument("--body", default="Hi! This is a test email.")
parser.add_argument("--attach", action="append", default=[], help="a file path; repeatable")
parser.add_argument("--in-reply-to", default="", help="the Message-ID this email answers")
args = parser.parse_args()

msg = EmailMessage()
msg["From"], msg["To"], msg["Subject"] = args.sender, args.to, args.subject
if args.cc:
    msg["Cc"] = args.cc
msg["Message-ID"] = make_msgid(domain="example.test")
if args.in_reply_to:
    msg["In-Reply-To"] = msg["References"] = args.in_reply_to
msg.set_content(args.body)
for path in map(Path, args.attach):
    maintype, subtype = (mimetypes.guess_type(path.name)[0] or "application/octet-stream").split("/")
    msg.add_attachment(path.read_bytes(), maintype=maintype, subtype=subtype, filename=path.name)

host, port = args.server.rsplit(":", 1)
with smtplib.SMTP(host, int(port)) as smtp:
    refused = smtp.send_message(msg)
print("Sent", msg["Message-ID"], "| refused:", refused or "none")
