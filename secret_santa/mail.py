"""Sending email. `outbox` writes to instance/outbox for development;
`resend` posts to the Resend API."""
import html as htmllib
import json
import re
import sqlite3
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from flask import current_app, render_template

from . import db, timeutil


class MailError(Exception):
    pass


def _send_outbox(to, subject, html, text):
    folder = Path(current_app.instance_path) / "outbox"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = f"{timeutil.now():%Y%m%d-%H%M%S}-{time.time_ns()}"
    slug = re.sub(r"[^a-z0-9]+", "-", subject.lower())[:40].strip("-")
    path = folder / f"{stamp}-{slug}.html"
    path.write_text(f"<!-- to: {to} | subject: {subject} -->\n{html}", encoding="utf-8")
    current_app.logger.info("outbox: %s -> %s", subject, to)


def _send_resend(to, subject, html, text):
    """Post to Resend, retrying briefly on rate limits, server errors and network blips.
    Every attempt carries the same idempotency key, so a retry after a timeout
    that Resend had in fact accepted doesn't send the email twice."""
    key = str(uuid.uuid4())
    for attempt in range(3):
        try:
            return _post_resend(to, subject, html, text, key)
        except _Retryable as exc:
            if attempt == 2:
                raise MailError(str(exc)) from exc
            time.sleep(1.5 * (attempt + 1))


class _Retryable(Exception):
    pass


def _post_resend(to, subject, html, text, key):
    body = json.dumps({
        "from": current_app.config["MAIL_FROM"],
        "to": [to],
        "subject": subject,
        "html": html,
        "text": text,
    }).encode()
    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=body,
        headers={
            "Authorization": f"Bearer {current_app.config['RESEND_API_KEY']}",
            "Content-Type": "application/json",
            "Idempotency-Key": key,
            "User-Agent": "secret-santa/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            if resp.status >= 300:
                raise MailError(f"Resend returned {resp.status}")
            return json.loads(resp.read() or b"{}").get("id")
    except urllib.error.HTTPError as exc:
        detail = f"Resend returned {exc.code}: {exc.read()[:300]!r}"
        if exc.code == 429 or exc.code >= 500:
            raise _Retryable(detail) from exc
        raise MailError(detail) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise _Retryable(f"Couldn't reach Resend: {exc}") from exc


def _html_to_text(html):
    html = re.sub(r"(?is)<(style|head).*?</\1>", "", html)
    html = re.sub(r'(?is)<div style="display:none[^"]*">.*?</div>', "", html)  # the preheader
    html = re.sub(r'(?is)<a [^>]*href="([^"]+)"[^>]*>(.*?)</a>', r"\2 (\1)", html)
    html = re.sub(r"(?i)<br\s*/?>|</p>|</h\d>|</tr>|</li>", "\n", html)
    html = re.sub(r"(?i)</td>", " ", html)
    text = htmllib.unescape(re.sub(r"<[^>]+>", "", html))
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def send(to, subject, template, *, event=None, participant=None, kind=None, **ctx):
    """Render emails/<template>.html and send it. Logs every send so reminders
    know what has gone out and admins can see who was invited when."""
    html = render_template(f"emails/{template}.html", subject=subject, event=event,
                           participant=participant, **ctx)
    text = _html_to_text(html)
    backend = current_app.config["MAIL_BACKEND"]
    provider_id = {"outbox": _send_outbox, "resend": _send_resend}[backend](to, subject, html, text)
    if backend != "outbox" and current_app.config.get("MAIL_COPY_OUTBOX"):
        _send_outbox(to, subject, html, text)
    row = (event["id"] if event else None, participant["id"] if participant else None, to, kind or template,
           timeutil.now_iso(), provider_id)
    # The email has gone. If it can't be logged, don't fail as if it hadn't,
    # or the next tick would send it again.
    for attempt in range(3):
        try:
            db.run("INSERT INTO email_log (event_id, participant_id, email, kind, sent_at, provider_id) "
                   "VALUES (?,?,?,?,?,?)", *row)
            return
        except sqlite3.Error:
            if attempt == 2:
                current_app.logger.exception("sent but couldn't log: %s", row)
                return
            time.sleep(1)
