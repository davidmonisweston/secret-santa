"""One-off repair (26 Oct 2026): put people a link scanner opted out back in, and say sorry.

A HEAD request to /p/<token>/out used to opt people out (fixed in routes/public.py).
This sets the given participants to confirmed, keeping their existing links, and
sends each one the "oops_youre_in" email. Safe to re-run: nobody gets it twice.

    .venv/bin/python scripts/oops_youre_in.py <event-slug> <participant id> [...]
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from secret_santa import create_app, services as s  # noqa: E402
from secret_santa.db import run  # noqa: E402


def main(slug, ids):
    app = create_app()
    with app.app_context():
        event = s.event_by_slug(slug)
        for pid in ids:
            p = s.participant_in_event(event, pid)
            if not p:
                print(f"{pid}: not in {slug}, skipped")
                continue
            if p["status"] != "confirmed":
                s.confirm(event, p)
            if s.has_sent(p["id"], "oops_youre_in"):
                print(f"{pid} {p['email']}: confirmed, already emailed")
                continue
            s.mail.send(p["email"], f"Oops, sorry! You're in {event['title']} 🎁", "oops_youre_in",
                        event=event, participant=p, kind="oops_youre_in", url=s.plink(p, "?edit=1"))
            print(f"{pid} {p['email']}: confirmed and emailed")


if __name__ == "__main__":
    main(sys.argv[1], [int(x) for x in sys.argv[2:]])
