"""The tick (every 15 minutes): automatic draw, catch-up delivery, escalating
reminders, the after-party nudge and tidying up. Safe to run as often as you
like; the email log stops anything going twice."""
import fcntl
import json
from datetime import timedelta
from pathlib import Path

from flask import current_app

from . import services as s
from . import timeutil
from .db import all_, one, run
from .draw import DrawError

INVITE_KINDS = ("invite", "invite_reminder")
BUY_THRESHOLDS = (21, 14, 7, 3, 1)


def _waking_hours():
    """Nudges wait for UK daytime. The draw and assignment emails don't."""
    return 8 <= timeutil.now().astimezone(timeutil.LONDON).hour < 20


def _sent(what, p, send, *args, **kw):
    """One bad address mustn't stop everyone after it getting theirs."""
    try:
        send(*args, **kw)
        return True
    except s.mail.MailError:
        current_app.logger.exception("%s failed for participant %s", what, p["id"])
        return False


def _log_marker(event, p, marker):
    run("INSERT INTO email_log (event_id, participant_id, email, kind, sent_at) VALUES (?,?,?,?,?)",
        event["id"], p["id"], p["email"], marker, timeutil.now_iso())


def _invite_reminder_due(p, days_to_draw):
    """Weekly, then three days and one day before the draw. Never twice in 20 hours."""
    last = max(filter(None, [s.last_sent(p["id"], INVITE_KINDS), p["invited_at"]]), default=None)
    if not last:
        return None  # added without sending; an organiser sends it
    since = (timeutil.now() - timeutil.parse(last)).total_seconds() / 86400
    if since < 0.83:
        return None
    if days_to_draw <= 1 and not s.has_sent(p["id"], "remind_1d"):
        return "remind_1d"
    if days_to_draw <= 3 and not s.has_sent(p["id"], "remind_3d"):
        return "remind_3d"
    if since >= 7:
        return "remind_weekly"
    return None


def _signup_reminders(event):
    days_to_draw = timeutil.days_until(event["draw_at"])
    for p in s.participants(event["id"], "invited"):
        marker = _invite_reminder_due(p, days_to_draw)
        if marker and _sent("invite reminder", p, s.send_invite, event, p, reminder=True):
            _log_marker(event, p, marker)
    # Link sign-ups who never clicked get one nudge only: the address may not be theirs.
    two_days_ago = timeutil.now() - timedelta(days=2)
    for p in s.participants(event["id"], "pending"):
        if timeutil.parse(p["created_at"]) < two_days_ago and not s.has_sent(p["id"], "confirm_reminder"):
            _sent("confirm reminder", p, s.nudge, event, p)


def _buy_reminders(event):
    days_left = timeutil.days_until(event["exchange_at"])
    passed = [t for t in BUY_THRESHOLDS if days_left <= t]
    if not passed:
        return
    kind = f"buy_{min(passed)}"
    assigned = {r["giver_id"]: r["assigned_at"]
                for r in all_("SELECT giver_id, assigned_at FROM assignments WHERE event_id = ?", event["id"])}
    for p in s.participants(event["id"], "confirmed"):
        if p["id"] not in assigned or p["bought_at"] or s.has_sent(p["id"], kind):
            continue
        # Don't nag someone who got their name in the last day.
        if (timeutil.now() - timeutil.parse(assigned[p["id"]])).total_seconds() < 86400:
            continue
        _sent("buy reminder", p, s.send_buy_reminder, event, p, kind)


def _after_exchange(event):
    if timeutil.days_until(event["exchange_at"]) > -0.5:
        return
    loop = s.loop_for(event["id"])
    for p in s.participants(event["id"], "confirmed"):
        if p["id"] in loop.values() and not p["received_at"] and not s.has_sent(p["id"], "after_party"):
            _sent("after-party email", p, s.mail.send, p["email"], "Did Santa deliver? 🎅 Say thanks (anonymously)",
                  "after_party", event=event, participant=p, kind="after_party", url=s.plink(p, "#from-your-santa"))


def _auto_wipe(event):
    days = event["wipe_after_days"] or 0
    if days and not event["wiped_at"] and timeutil.days_until(event["exchange_at"]) < -days:
        s.purge_personal_data(event)


def _draw_due(event):
    if event["draw_failed_at"] or timeutil.days_until(event["draw_at"]) > 0:
        return
    try:
        s.run_draw(event)
    except DrawError as exc:
        if one("SELECT status FROM events WHERE id = ?", event["id"])["status"] == "drawn":
            return  # an organiser pressed "Draw now" at the same moment: all good
        told = [_sent("draw failure notice", admin, s.mail.send, admin["email"],
                      f"The draw for {event['title']} needs you ⚠️", "admin_draw_failed", event=event,
                      kind="admin_draw_failed", reason=str(exc), url=s.link(f"/admin/e/{event['slug']}"))
                for admin in s.admins_of(event["id"])]
        if any(told):  # otherwise try again next tick, so somebody hears about it
            run("UPDATE events SET draw_failed_at = ? WHERE id = ?", timeutil.now_iso(), event["id"])
        return
    s.deliver(event["id"])


def tick():
    # The timer and a hand-run tick must not both send the same reminders.
    with open(Path(current_app.instance_path) / "tick.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            current_app.logger.warning("tick already running, skipped")
            return
        _tick()


def _tick():
    daytime = _waking_hours()
    problems = []
    for event in all_("SELECT * FROM events"):
        try:
            if event["status"] == "open":
                if timeutil.days_until(event["draw_at"]) <= 0:
                    _draw_due(event)
                elif daytime:
                    _signup_reminders(event)
            elif s.event_phase(event) == "shopping":
                # Anything the draw, a swap or a removal couldn't email first time.
                s.deliver(event["id"], older_than_seconds=120)
                if daytime:
                    _buy_reminders(event)
            else:
                if daytime:
                    _after_exchange(event)
                _auto_wipe(event)
        except Exception as exc:  # one broken event mustn't stop the others
            current_app.logger.exception("tick failed for event %s", event["id"])
            problems.append(f"{event['title']}: the tick failed ({exc.__class__.__name__}: {exc})")
        problems += _stuck(event)
    s.prune_housekeeping()
    _raise_the_alarm(problems)
    write_heartbeat(problems)


def _stuck(event):
    """Things nobody would otherwise notice until it's too late."""
    found = []
    event = s.event_by_id(event["id"])
    if event["status"] == "drawn" and s.undelivered(event["id"], older_than_seconds=3600):
        n = len(s.undelivered(event["id"], older_than_seconds=3600))
        found.append(f"{event['title']}: {n} people still haven't had their assignment email after an hour")
    if event["status"] == "open" and timeutil.days_until(event["draw_at"]) < -1 / 24 and not event["draw_failed_at"]:
        found.append(f"{event['title']}: the draw was due over an hour ago and hasn't happened")
    return found


def _raise_the_alarm(problems):
    """Email the site's creators, at most every six hours, when something's stuck."""
    if not problems or not s.rate_ok("alarm", 1, 6 * 3600):
        return
    for email in sorted(current_app.config["CREATOR_EMAILS"]):
        try:
            s.mail.send(email, "Secret Santa needs a look ⚠️", "admin_alarm", kind="admin_alarm", problems=problems)
        except s.mail.MailError:
            current_app.logger.exception("alarm email failed")


HEARTBEAT = "heartbeat.json"


def write_heartbeat(problems):
    """What /healthz reports: when the tick last finished, and whether it was
    happy. A tick that dies before getting here leaves the time to go stale,
    which the watcher outside notices."""
    path = Path(current_app.instance_path) / HEARTBEAT
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"at": timeutil.now_iso(), "problems": len(problems)}))
    tmp.replace(path)


def read_heartbeat():
    try:
        return json.loads((Path(current_app.instance_path) / HEARTBEAT).read_text())
    except (OSError, ValueError):
        return None
