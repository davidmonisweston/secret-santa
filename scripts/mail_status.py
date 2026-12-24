"""Ask Resend what happened to every email the app has logged.

    DATABASE=instance/live.db .venv/bin/python scripts/mail_status.py [--since 2026-10-19T12:00]
"""
import json
import os
import sqlite3
import sys
import urllib.request
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path.home() / ".config/secret-santa/secret.env")
key = os.environ["RESEND_API_KEY"]
db = sqlite3.connect(os.environ.get("DATABASE", "instance/live.db"))
since = sys.argv[sys.argv.index("--since") + 1] if "--since" in sys.argv else ""
rows = db.execute("SELECT sent_at, email, kind, provider_id FROM email_log WHERE provider_id IS NOT NULL "
                  "AND sent_at >= ? ORDER BY id", (since,)).fetchall()
counts = {}
for sent_at, email, kind, pid in rows:
    req = urllib.request.Request(f"https://api.resend.com/emails/{pid}",
                                 headers={"Authorization": f"Bearer {key}", "User-Agent": "secret-santa/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        event = json.loads(resp.read()).get("last_event")
    counts[event] = counts.get(event, 0) + 1
    print(f"{sent_at}  {event:<10} {kind:<18} {email}")
print("totals:", counts)
