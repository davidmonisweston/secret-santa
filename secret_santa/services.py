"""Everything that changes state. Routes and the reminder tick call these."""
import base64
import fcntl
import hashlib
import hmac
import re
import secrets
import threading
from pathlib import Path
from datetime import timedelta

from flask import current_app

from . import mail, timeutil
from .db import all_, one, run, transaction
from .draw import DrawError, make_loop, splice_in, splice_out, splice_out_keeping_rules, swap_candidates

EMAIL_RE = re.compile(r"^[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+$")

DEFAULT_GUIDELINES = """Stick to the budget. Honestly. Nobody wants a bidding war.
No alcohol, no smellies, nothing you'd be embarrassed to open in front of your manager.
Check their dislikes and allergies before you buy.
Gag gifts are fine if they're actually funny. They usually aren't.
Wrap it, and write their name on it. Not yours, obviously."""

# Link sign-ups that never clicked their email; past this, the sign-up link pauses.
MAX_PENDING_PER_EVENT = 60


class LimitReached(Exception):
    pass


def link(path):
    return current_app.config["BASE_URL"].rstrip("/") + path


def new_token(nbytes=24):
    return secrets.token_urlsafe(nbytes)


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def clean_email(value):
    value = (value or "").strip().lower()
    return value if EMAIL_RE.match(value) else None


def parse_email_list(text):
    """Pull every email address out of pasted text (one per line, commas,
    'Name <a@b.com>', a column from a spreadsheet...)."""
    return list(parse_people(text))


def parse_people(text):
    """{email: name} from pasted text; the name is '' unless given as 'Name <email>'."""
    people = {}
    pattern = r"(?:([^<>,;\n]+?)\s*<)?([^\s<>,;\"'()]+@[^\s<>,;\"'()]+\.[^\s<>,;\"'()]+)"
    for match in re.finditer(pattern, text or ""):
        email = clean_email(match.group(2))
        if email and email not in people:
            people[email] = (match.group(1) or "").strip().strip('"')[:80]
    return people


def domain_allowed(event, email):
    domains = [d.strip().lstrip("@").lower() for d in event["allowed_domains"].split(",") if d.strip()]
    return not domains or email.rsplit("@", 1)[1] in domains


# ---------------------------------------------------------------- personal links
# The database holds only a hash of each personal link. The link itself is
# rebuilt from a random nonce and the server's SECRET_KEY, so a copy of the
# database alone opens nobody's page. Rotating SECRET_KEY breaks every link.

def _derive(nonce):
    key = current_app.config["SECRET_KEY"].encode()
    digest = hmac.new(key, f"participant:{nonce}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")[:32]


def ptoken(p):
    """The personal link token for a participant row."""
    return _derive(p["token_nonce"])


def _new_link_fields():
    nonce = new_token(12)
    return nonce, _hash(_derive(nonce))


def plink(p, suffix=""):
    return link(f"/p/{ptoken(p)}{suffix}")


def migrate_tokens(app):
    """One-off: rows from before hashing get a nonce and a hashed token."""
    from .db import connect
    conn = connect(app.config["DATABASE"])
    with app.app_context():
        for row in conn.execute("SELECT id FROM participants WHERE token_nonce IS NULL").fetchall():
            nonce, hashed = _new_link_fields()
            conn.execute("UPDATE participants SET token_nonce = ?, token = ? WHERE id = ?", (nonce, hashed, row["id"]))
    conn.close()


# ---------------------------------------------------------------- rate limits

def rate_ok(bucket, limit, window_seconds):
    """Count a hit against `bucket`; False once there are more than `limit` in the window."""
    since = timeutil.iso(timeutil.now() - timedelta(seconds=window_seconds))
    n = one("SELECT count(*) AS n FROM rate_hits WHERE bucket = ? AND at > ?", bucket, since)["n"]
    if n >= limit:
        return False
    run("INSERT INTO rate_hits (bucket, at) VALUES (?, ?)", bucket, timeutil.now_iso())
    return True


def prune_housekeeping():
    run("DELETE FROM rate_hits WHERE at < ?", timeutil.iso(timeutil.now() - timedelta(days=1)))
    run("DELETE FROM login_tokens WHERE expires_at < ?", timeutil.iso(timeutil.now() - timedelta(days=1)))


# ---------------------------------------------------------------- lookups

def event_by_slug(slug):
    return one("SELECT * FROM events WHERE slug = ?", slug)


def event_by_id(event_id):
    return one("SELECT * FROM events WHERE id = ?", event_id)


def participant_by_token(token):
    return one("SELECT * FROM participants WHERE token = ?", _hash(token))


def participant(pid):
    return one("SELECT * FROM participants WHERE id = ?", pid)


def participant_in_event(event, pid):
    """A participant of this event (never another event's), or None."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    return one("SELECT * FROM participants WHERE id = ? AND event_id = ? AND status != 'removed'", pid, event["id"])


def participants(event_id, *statuses):
    if statuses:
        marks = ",".join("?" * len(statuses))
        return all_(f"SELECT * FROM participants WHERE event_id = ? AND status IN ({marks}) ORDER BY lower(name), email",
                    event_id, *statuses)
    return all_("SELECT * FROM participants WHERE event_id = ? AND status != 'removed' "
                "ORDER BY name = '', lower(name), email", event_id)


def admin_role(event_id, email):
    row = one("SELECT role FROM event_admins WHERE event_id = ? AND email = ?", event_id, email)
    return row["role"] if row else None


def is_creator(email):
    cfg = current_app.config
    if not email:
        return False
    if email in cfg["CREATOR_EMAILS"]:
        return True
    return email.rsplit("@", 1)[1] in cfg["CREATOR_DOMAINS"]


def loop_for(event_id):
    return {r["giver_id"]: r["recipient_id"]
            for r in all_("SELECT giver_id, recipient_id FROM assignments WHERE event_id = ?", event_id)}


def recipient_of(p):
    return one("""SELECT p.* FROM assignments a JOIN participants p ON p.id = a.recipient_id
                  WHERE a.event_id = ? AND a.giver_id = ?""", p["event_id"], p["id"])


def santa_of(p):
    return one("""SELECT p.* FROM assignments a JOIN participants p ON p.id = a.giver_id
                  WHERE a.event_id = ? AND a.recipient_id = ?""", p["event_id"], p["id"])


def last_sent(participant_id, kinds=None):
    if kinds:
        marks = ",".join("?" * len(kinds))
        row = one(f"SELECT max(sent_at) AS t FROM email_log WHERE participant_id = ? AND kind IN ({marks})",
                  participant_id, *kinds)
    else:
        row = one("SELECT max(sent_at) AS t FROM email_log WHERE participant_id = ?", participant_id)
    return row["t"]


def has_sent(participant_id, kind):
    return one("SELECT 1 AS x FROM email_log WHERE participant_id = ? AND kind = ?", participant_id, kind) is not None


# Organisers can be participants too. The times of these emails, side by side
# across people, would show who is whose Santa.
PAIRING_KINDS = ("message", "tag_updated")


def email_history(p, for_organisers=False):
    rows = all_("SELECT kind, sent_at FROM email_log WHERE participant_id = ? ORDER BY sent_at DESC, id DESC", p["id"])
    return [r for r in rows if not (for_organisers and r["kind"] in PAIRING_KINDS)]


def event_phase(event):
    """signup -> shopping (after draw) -> wrapped (after the exchange)."""
    if event["status"] != "drawn":
        return "signup"
    if timeutil.now() < timeutil.parse(event["exchange_at"]):
        return "shopping"
    return "wrapped"


def admins_of(event_id):
    return all_("SELECT * FROM event_admins WHERE event_id = ? ORDER BY role = 'owner' DESC, added_at", event_id)


def _notify_admins(event, subject, template, kind, editors_only=False, **ctx):
    for admin in admins_of(event["id"]):
        if editors_only and admin["role"] == "viewer":
            continue
        try:
            mail.send(admin["email"], subject, template, event=event, kind=kind, **ctx)
        except mail.MailError:
            current_app.logger.exception("admin notification failed")


# ---------------------------------------------------------------- admin login

def can_sign_in(email):
    return is_creator(email) or one("SELECT 1 AS x FROM event_admins WHERE email = ?", email) is not None


def send_login_link(email):
    recent = one("SELECT count(*) AS n FROM login_tokens WHERE email = ? AND created_at > ?",
                 email, timeutil.iso(timeutil.now() - timedelta(hours=1)))["n"]
    if recent >= 5 or not can_sign_in(email):
        return
    token = new_token()
    run("INSERT INTO login_tokens (token_hash, email, created_at, expires_at) VALUES (?,?,?,?)",
        _hash(token), email, timeutil.now_iso(), timeutil.iso(timeutil.now() + timedelta(minutes=30)))
    mail.send(email, "Your Secret Santa sign-in link 🔑", "login", kind="login",
              url=link(f"/admin/login/{token}"))


def send_login_link_in_background(email):
    """Same response time whether or not the address is an organiser's."""
    app = current_app._get_current_object()

    def work():
        with app.app_context():
            try:
                send_login_link(email)
            except Exception:
                app.logger.exception("login email failed")

    if app.config.get("TESTING"):
        work()
    else:
        threading.Thread(target=work, daemon=True).start()


def use_login_token(token):
    row = one("SELECT * FROM login_tokens WHERE token_hash = ?", _hash(token))
    if not row or row["used_at"] or timeutil.parse(row["expires_at"]) < timeutil.now():
        return None
    run("UPDATE login_tokens SET used_at = ? WHERE token_hash = ?", timeutil.now_iso(), _hash(token))
    return row["email"]


# ---------------------------------------------------------------- events

def _slugify(text):
    base = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "secret-santa"
    slug, n = base, 2
    while event_by_slug(slug):
        slug, n = f"{base}-{n}", n + 1
    return slug


EVENT_FIELDS = ("org_name", "title", "budget", "currency", "draw_at", "exchange_at", "location_name",
                "location_address", "collection_info", "guidelines", "allowed_domains", "reveal_santas",
                "wipe_after_days")


def create_event(fields, owner_email, taking_part=True):
    slug = _slugify(f"{fields['org_name']} {timeutil.parse(fields['exchange_at']).year}")
    with transaction():
        cur = run(f"""INSERT INTO events (slug, signup_token, created_by, created_at, {', '.join(EVENT_FIELDS)})
                      VALUES (?,?,?,?,{','.join('?' * len(EVENT_FIELDS))})""",
                  slug, new_token(12), owner_email, timeutil.now_iso(), *[fields[f] for f in EVENT_FIELDS])
        run("INSERT INTO event_admins (event_id, email, role, added_at) VALUES (?,?,?,?)",
            cur.lastrowid, owner_email, "owner", timeutil.now_iso())
    event = event_by_id(cur.lastrowid)
    if taking_part:
        set_taking_part(event, owner_email, True)
    return event


def plan_changes(event, fields):
    """What people act on that this save would change, once names are drawn. Empty before the draw."""
    if event["status"] != "drawn":
        return []
    return sorted({label for key, label in PLAN_FIELDS if (fields[key] or "") != (event[key] or "")})


def update_event(event, fields, tell_everyone=False):
    """Save the details. The organiser decides, each time, whether a change of plan is emailed out."""
    changed = plan_changes(event, fields)
    run(f"UPDATE events SET {', '.join(f + ' = ?' for f in EVENT_FIELDS)} WHERE id = ?",
        *[fields[f] for f in EVENT_FIELDS], event["id"])
    if fields["draw_at"] != event["draw_at"]:
        run("UPDATE events SET draw_failed_at = NULL WHERE id = ?", event["id"])
    if tell_everyone and changed:
        in_background(tell_everyone_the_plan_changed, event["id"], changed)


# Details people act on after the draw: if these move, the organiser is asked whether to tell everyone.
PLAN_FIELDS = (("exchange_at", "when the gift swap is"), ("location_name", "where it is"),
               ("location_address", "where it is"), ("collection_info", "how gifts are collected"),
               ("budget", "the budget"))


def tell_everyone_the_plan_changed(event_id, changed):
    event = event_by_id(event_id)
    what = sorted(set(changed))
    for p in participants(event_id, "confirmed"):
        try:
            mail.send(p["email"], f"Change of plan for {event['title']} 📅", "plan_changed", event=event,
                      participant=p, kind="plan_changed", changed=what, url=plink(p))
        except mail.MailError:
            current_app.logger.exception("plan change email failed for participant %s", p["id"])


def add_admin(event, email, role, added_by, taking_part=True):
    """Add or re-role an organiser. The owner's own role never changes here."""
    current = admin_role(event["id"], email)
    if current == "owner":
        raise ValueError("That's the owner. To hand over, use 'Make owner' on someone else.")
    run("""INSERT INTO event_admins (event_id, email, role, added_at) VALUES (?,?,?,?)
           ON CONFLICT(event_id, email) DO UPDATE SET role = excluded.role""",
        event["id"], email, role, timeutil.now_iso())
    p = set_taking_part(event, email, True) if taking_part and current is None else None
    if current is None:
        mail.send(email, f"You're helping run {event['title']} 🎄", "admin_added", event=event, kind="admin_added",
                  role=role, added_by=added_by, url=link(f"/admin/e/{event['slug']}"),
                  my_url=plink(p) if p else None)


def remove_admin(event, admin_id):
    run("DELETE FROM event_admins WHERE id = ? AND event_id = ? AND role != 'owner'", admin_id, event["id"])


def transfer_ownership(event, from_email, admin_id):
    target = one("SELECT * FROM event_admins WHERE id = ? AND event_id = ?", admin_id, event["id"])
    if not target or target["email"] == from_email:
        return False
    with transaction():
        run("UPDATE event_admins SET role = 'owner' WHERE id = ?", target["id"])
        run("UPDATE event_admins SET role = 'editor' WHERE event_id = ? AND email = ?", event["id"], from_email)
    return True


def my_participation(event, email):
    return one("SELECT * FROM participants WHERE event_id = ? AND email = ? AND status != 'removed'",
               event["id"], email)


def set_taking_part(event, email, yes):
    """An organiser opting themselves in or out. Returns their participant row."""
    p = one("SELECT * FROM participants WHERE event_id = ? AND email = ?", event["id"], email)
    if yes:
        if not p:
            nonce, hashed = _new_link_fields()
            # DO NOTHING: a double-click mustn't crash on the second insert.
            run("""INSERT INTO participants (event_id, email, status, source, token, token_nonce, invited_at, created_at)
                   VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(event_id, email) DO NOTHING""",
                event["id"], email, "invited", "organiser", hashed, nonce, timeutil.now_iso(), timeutil.now_iso())
        elif p["status"] in ("declined", "removed"):
            _reset(p, "invited", "organiser")
            run("UPDATE participants SET invited_at = ? WHERE id = ?", timeutil.now_iso(), p["id"])
    elif p and p["status"] in ("invited", "pending", "confirmed"):
        decline_unless_drawn(event, p)
    return one("SELECT * FROM participants WHERE event_id = ? AND email = ?", event["id"], email)


# ---------------------------------------------------------------- sign-up

def _reset(p, status, source):
    """Reuse a row (removed, or an unverified sign-up) as a fresh start, with a new link."""
    nonce, hashed = _new_link_fields()
    run("""UPDATE participants SET status = ?, source = ?, name = '', likes = '', dislikes = '', wishlist_url = '',
           sizes = '', delivery = 'venue', address = '', token = ?, token_nonce = ?, invited_at = NULL,
           confirmed_at = NULL, declined_at = NULL, bought_at = NULL, received_at = NULL, joined_after_draw = 0
           WHERE id = ?""", status, source, hashed, nonce, p["id"])


def invite_emails(event, emails, send_now=True, names=None):
    """Add provisional emails. Returns (added, skipped_existing, reminded).

    Someone who used the sign-up link but never clicked the confirmation keeps
    their tag and is reminded to confirm, rather than being started again. The
    confirmation page shows what was typed, so if it wasn't them they can see it.
    """
    added, skipped, pending, names = [], [], [], names or {}
    with transaction():
        for email in emails:
            existing = one("SELECT * FROM participants WHERE event_id = ? AND email = ?", event["id"], email)
            if existing and existing["status"] == "pending":
                if send_now:
                    pending.append(existing)
                else:
                    skipped.append(email)
                continue
            if existing and existing["status"] != "removed":
                skipped.append(email)
                continue
            if existing:
                _reset(existing, "invited", "list")
                run("UPDATE participants SET name = ? WHERE id = ?", names.get(email, ""), existing["id"])
            else:
                nonce, hashed = _new_link_fields()
                run("""INSERT INTO participants (event_id, email, name, status, source, token, token_nonce, created_at)
                       VALUES (?,?,?,?,?,?,?,?)""", event["id"], email, names.get(email, ""), "invited", "list",
                    hashed, nonce, timeutil.now_iso())
            added.append(email)
    if send_now:  # after the draw too: the invite says they'd be squeezed in late
        for email in added:
            p = one("SELECT * FROM participants WHERE event_id = ? AND email = ?", event["id"], email)
            try:
                send_invite(event, p)
            except mail.MailError:
                current_app.logger.exception("invite failed for %s", email)  # stays "Not sent yet"
    reminded = []
    for p in pending:
        try:
            nudge(event, p)  # "You signed up, but never clicked the link"
            reminded.append(p["email"])
        except mail.MailError:
            current_app.logger.exception("confirm reminder failed for %s", p["email"])
            skipped.append(p["email"])
    return added, skipped, reminded


def send_invite(event, p, reminder=False):
    if p["source"] == "organiser":
        subject = f"Fill in your tag for {event['title']} ✏️"
    else:
        subject = (f"Reminder: are you in for {event['title']}? 🎅" if reminder
                   else f"You're invited to {event['title']} 🎁")
    mail.send(p["email"], subject, "invite", event=event, participant=p,
              kind="invite_reminder" if reminder else "invite", reminder=reminder, url=plink(p))
    if not reminder:
        run("UPDATE participants SET invited_at = ? WHERE id = ?", timeutil.now_iso(), p["id"])


DETAIL_FIELDS = ("name", "likes", "dislikes", "wishlist_url", "sizes", "delivery", "address")


def save_details(p, details):
    run(f"UPDATE participants SET {', '.join(f + ' = ?' for f in DETAIL_FIELDS)} WHERE id = ?",
        *[details[f] for f in DETAIL_FIELDS], p["id"])


def signup_via_link(event, email, details):
    """Someone used the shareable link. They stay 'pending' until they press the
    button in the email we send, which proves the address is theirs."""
    p = one("SELECT * FROM participants WHERE event_id = ? AND email = ?", event["id"], email)
    recently = p and one("""SELECT 1 AS x FROM email_log WHERE participant_id = ? AND kind IN ('confirm', 'your_link')
                            AND sent_at > ?""", p["id"], timeutil.iso(timeutil.now() - timedelta(minutes=10)))
    if p and p["status"] == "confirmed":
        if not recently:
            mail.send(email, f"Your {event['title']} link 🎁", "your_link", event=event, participant=p,
                      kind="your_link", url=plink(p))
        return p
    if not p or p["status"] != "pending":
        pending = one("SELECT count(*) AS n FROM participants WHERE event_id = ? AND status = 'pending'",
                      event["id"])["n"]
        if pending >= MAX_PENDING_PER_EVENT:
            raise LimitReached("Lots of people have signed up without confirming. Ask an organiser to invite you.")
    with transaction():
        if p:
            if p["status"] in ("invited", "declined"):
                # Keep their link: the invite email they may still click must keep working.
                run("UPDATE participants SET status = 'pending', declined_at = NULL WHERE id = ?", p["id"])
            elif p["status"] != "pending":
                _reset(p, "pending", "link")
            else:
                run("UPDATE participants SET source = 'link' WHERE id = ?", p["id"])
        else:
            nonce, hashed = _new_link_fields()
            run("""INSERT INTO participants (event_id, email, status, source, token, token_nonce, created_at)
                   VALUES (?,?,?,?,?,?,?) ON CONFLICT(event_id, email) DO NOTHING""",
                event["id"], email, "pending", "link", hashed, nonce, timeutil.now_iso())
        p = one("SELECT * FROM participants WHERE event_id = ? AND email = ?", event["id"], email)
        save_details(p, details)
    if not recently:
        mail.send(email, f"Nearly there: confirm your spot in {event['title']} ✨", "confirm", event=event, participant=p,
                  kind="confirm", url=plink(p))
    return p


def confirm(event, p, details=None):
    """Lock someone in. Late arrivals after the draw join the latecomer queue."""
    if details:
        save_details(p, details)
    after_draw = event["status"] == "drawn"
    # Someone counted in by an organiser may not have filled in their tag yet;
    # their Santa still needs a name to put on the parcel.
    run("""UPDATE participants SET status = 'confirmed', confirmed_at = coalesce(confirmed_at, ?),
           declined_at = NULL, joined_after_draw = ?, name = CASE WHEN name = '' THEN ? ELSE name END
           WHERE id = ?""",
        timeutil.now_iso(), 1 if after_draw else 0, name_from_email(p["email"]), p["id"])
    p = participant(p["id"])
    if after_draw:
        _notify_admins(event, f"A latecomer wants in: {p['name'] or p['email']} 🛷", "admin_latecomer",
                       "admin_latecomer", editors_only=True, latecomer=p,
                       url=link(f"/admin/e/{event['slug']}#latecomers"))
    return p


def name_from_email(email):
    """'jo.bloggs@x.org' -> 'Jo Bloggs'."""
    return " ".join(w.capitalize() for w in re.split(r"[._+-]+", email.split("@")[0]) if w)[:80]


# Everything on someone's tag except their name.
PRIVATE_DETAILS = "likes = '', dislikes = '', wishlist_url = '', sizes = '', delivery = 'venue', address = ''"


def decline(event, p):
    """Out, and their tag goes with them: we've no reason to keep it."""
    run(f"UPDATE participants SET status = 'declined', declined_at = ?, {PRIVATE_DETAILS} WHERE id = ?",
        timeutil.now_iso(), p["id"])


def decline_unless_drawn(event, p):
    """Opt someone out unless they're already in the draw. Checked under the
    write lock, so an opt-out landing as the names are drawn can't leave a
    'declined' person with a Santa buying for them."""
    with transaction():
        if p["id"] in loop_for(event["id"]):
            return False
        decline(event, p)
    return True


def update_my_details(event, p, details):
    """Participants can update their tag any time before the party. After the
    draw, their Santa gets a heads-up that something changed."""
    save_details(p, details)
    santa = santa_of(p) if event["status"] == "drawn" else None
    if santa:
        try:
            mail.send(santa["email"], f"{details['name']} updated their gift tag ✏️", "tag_updated", event=event,
                      participant=santa, kind="tag_updated", recipient=participant(p["id"]),
                      url=plink(santa, "#your-giftee"))
        except mail.MailError:
            current_app.logger.exception("tag update notice failed")


def admin_edit_person(event, p, name, email):
    """Organisers may fix a name or email; private details stay the participant's.

    The personal link opens someone's page, so changing their email must not
    become a way for an organiser to read it: after the draw it's refused for
    anyone in the draw, and before then a confirmed person gets a fresh link
    and their old address is told."""
    moving = email != p["email"]
    if moving:
        clash = one("SELECT 1 AS x FROM participants WHERE event_id = ? AND email = ? AND id != ?",
                    event["id"], email, p["id"])
        if clash:
            raise ValueError("Someone in this exchange already has that email.")
        if not domain_allowed(event, email):
            raise ValueError(f"Use a work address ({event['allowed_domains']}).")
        if p["id"] in loop_for(event["id"]):
            raise ValueError("Names are drawn, so their email can't change now: it would send their page, "
                             "and who they're buying for, somewhere new. They can keep using their link.")
    run("UPDATE participants SET name = ?, email = ? WHERE id = ?", name, email, p["id"])
    if not moving:
        return
    if p["status"] == "confirmed":
        nonce, hashed = _new_link_fields()
        run("UPDATE participants SET token = ?, token_nonce = ? WHERE id = ?", hashed, nonce, p["id"])
        try:
            mail.send(p["email"], f"Your {event['title']} email was changed", "email_changed", event=event,
                      kind="email_changed", new_email=email,
                      organisers=[a["email"] for a in admins_of(event["id"]) if a["role"] != "viewer"])
        except mail.MailError:
            current_app.logger.exception("email change notice failed")
    resend_link(event, participant(p["id"]))


# ---------------------------------------------------------------- the draw

def exclusion_pairs(event_id):
    return [(r["a_id"], r["b_id"]) for r in all_("SELECT a_id, b_id FROM exclusions WHERE event_id = ?", event_id)]


def run_draw(event):
    """Draw names. Emails go out afterwards via deliver(), so a slow mail
    provider can't leave the draw half-done."""
    with transaction():
        latest = event_by_id(event["id"])
        if latest["status"] == "drawn":
            raise DrawError("Names have already been drawn.")
        confirmed = participants(event["id"], "confirmed")
        loop = make_loop([p["id"] for p in confirmed], exclusion_pairs(event["id"]))
        stamp = timeutil.now_iso()
        run("DELETE FROM assignments WHERE event_id = ?", event["id"])
        for giver, recipient in loop.items():
            run("INSERT INTO assignments (event_id, giver_id, recipient_id, assigned_at) VALUES (?,?,?,?)",
                event["id"], giver, recipient, stamp)
        run("UPDATE events SET status = 'drawn', drawn_at = ?, draw_failed_at = NULL WHERE id = ?",
            stamp, event["id"])
        # Invitees who never answered are out. Unconfirmed link sign-ups stay
        # pending: if they click later, they become latecomers.
        run("""UPDATE participants SET status = 'declined', declined_at = ?
               WHERE event_id = ? AND status = 'invited'""", stamp, event["id"])
    return len(loop)


def undelivered(event_id, older_than_seconds=0):
    """Givers whose current assignment hasn't been emailed yet."""
    cutoff = timeutil.iso(timeutil.now() - timedelta(seconds=older_than_seconds))
    return all_("""SELECT p.*, a.assigned_at,
                   (SELECT count(*) FROM email_log l WHERE l.participant_id = p.id AND l.kind = 'assignment') AS before
                   FROM assignments a JOIN participants p ON p.id = a.giver_id
                   WHERE a.event_id = ? AND a.assigned_at <= ?
                   AND NOT EXISTS (SELECT 1 FROM email_log l WHERE l.participant_id = p.id
                                   AND l.kind = 'assignment' AND l.sent_at >= a.assigned_at)""", event_id, cutoff)


def deliver(event_id, older_than_seconds=0):
    """Send every assignment email that's due, one failure at a time, then tell
    the organisers once everyone's had theirs. Safe to call repeatedly."""
    event = event_by_id(event_id)
    if not event or event["status"] != "drawn":
        return 0
    # One sender at a time per event (the tick, the "Draw now" thread, a swap or
    # a removal), so nobody gets the same assignment email twice.
    with open(Path(current_app.instance_path) / f"deliver-{event_id}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _deliver(event, older_than_seconds)


def _deliver(event, older_than_seconds):
    event_id = event["id"]
    sent = failed_in_a_row = 0
    for p in undelivered(event_id, older_than_seconds):
        try:
            send_assignment(event, p, changed=p["before"] > 0)
            sent += 1
            failed_in_a_row = 0
        except mail.MailError:
            current_app.logger.exception("assignment email failed for participant %s", p["id"])
            failed_in_a_row += 1
            if failed_in_a_row >= 3:
                break  # the mail service is down: the tick tries again in 15 minutes
    if not undelivered(event_id) and not one("SELECT 1 AS x FROM email_log WHERE event_id = ? AND kind = 'admin_drawn'",
                                             event_id):
        _notify_admins(event, f"Names drawn for {event['title']} 🎉", "admin_drawn", "admin_drawn",
                       count=len(loop_for(event_id)), url=link(f"/admin/e/{event['slug']}"))
    return sent


def deliver_in_background(event_id):
    in_background(deliver, event_id)


def in_background(job, *args):
    """Run a batch of emails without keeping the page (and the worker) waiting."""
    app = current_app._get_current_object()

    def work():
        with app.app_context():
            try:
                job(*args)
            except Exception:
                app.logger.exception("background %s failed", job.__name__)

    if app.config.get("TESTING"):
        work()
    else:
        threading.Thread(target=work, daemon=True).start()


def send_assignment(event, p, changed=False):
    subject = ("Change of plan: you've got someone new to buy for 🔀" if changed
               else "🥁 You're Secret Santa for… (open to find out)")
    mail.send(p["email"], subject, "assignment", event=event, participant=p, kind="assignment",
              changed=changed, url=plink(p))


def add_exclusion(event, a_id, b_id):
    a, b = participant_in_event(event, a_id), participant_in_event(event, b_id)
    if not a or not b or a["id"] == b["id"]:
        return False
    lo, hi = sorted((a["id"], b["id"]))
    run("INSERT OR IGNORE INTO exclusions (event_id, a_id, b_id) VALUES (?,?,?)", event["id"], lo, hi)
    return True


def remove_exclusion(event, exclusion_id):
    run("DELETE FROM exclusions WHERE id = ? AND event_id = ?", exclusion_id, event["id"])


def exclusions_named(event_id):
    return all_("""SELECT x.id, a.name AS a_name, a.email AS a_email, b.name AS b_name, b.email AS b_email
                   FROM exclusions x
                   JOIN participants a ON a.id = x.a_id AND a.event_id = x.event_id
                   JOIN participants b ON b.id = x.b_id AND b.event_id = x.event_id
                   WHERE x.event_id = ?""", event_id)


# ---------------------------------------------------------------- shopping

def mark_bought(p):
    run("UPDATE participants SET bought_at = coalesce(bought_at, ?) WHERE id = ?", timeutil.now_iso(), p["id"])


def unmark_bought(p):
    run("UPDATE participants SET bought_at = NULL WHERE id = ?", p["id"])


def mark_received(p):
    run("UPDATE participants SET received_at = coalesce(received_at, ?) WHERE id = ?", timeutil.now_iso(), p["id"])


def thread(event_id, giver_id, recipient_id):
    return all_("""SELECT * FROM messages WHERE event_id = ? AND giver_id = ? AND recipient_id = ?
                   ORDER BY created_at, id""", event_id, giver_id, recipient_id)


def post_message(event, giver, recipient, sender, kind, body):
    run("""INSERT INTO messages (event_id, giver_id, recipient_id, sender, kind, body, created_at)
           VALUES (?,?,?,?,?,?,?)""", event["id"], giver["id"], recipient["id"], sender, kind, body, timeutil.now_iso())
    if sender == "giver":
        mail.send(recipient["email"], "Your Secret Santa has a question 🤫", "message_to_recipient",
                  event=event, participant=recipient, kind="message", body=body,
                  url=plink(recipient, "#from-your-santa"))
    else:
        subject = ("Your giftee sent a thank-you 💌" if kind == "thanks"
                   else f"{recipient['name']} answered your question 💬")
        question = None
        if kind == "answer":
            row = one("""SELECT body FROM messages WHERE event_id = ? AND giver_id = ? AND recipient_id = ?
                         AND sender = 'giver' ORDER BY created_at DESC, id DESC LIMIT 1""",
                      event["id"], giver["id"], recipient["id"])
            question = row and row["body"]
        mail.send(giver["email"], subject, "message_to_giver", event=event, participant=giver, kind="message",
                  body=body, message_kind=kind, recipient=recipient, question=question,
                  url=plink(giver, "#your-giftee"))


def report_message(event, reporter, message_id):
    """Flag a message to the organisers. They see the message, not who sent it."""
    m = one("""SELECT * FROM messages WHERE id = ? AND event_id = ? AND (giver_id = ? OR recipient_id = ?)""",
            message_id, event["id"], reporter["id"], reporter["id"])
    if not m or m.get("reported_at"):
        return False
    from_reporter = (m["sender"] == "giver" and m["giver_id"] == reporter["id"]) or \
                    (m["sender"] == "recipient" and m["recipient_id"] == reporter["id"])
    if from_reporter:
        return False
    run("UPDATE messages SET reported_at = ? WHERE id = ?", timeutil.now_iso(), m["id"])
    _notify_admins(event, f"A message in {event['title']} was reported 🚩", "admin_report", "admin_report",
                   editors_only=True, body=m["body"], reporter=reporter)
    return True


# ---------------------------------------------------------------- latecomers and leavers

def latecomers(event_id):
    return all_("""SELECT p.* FROM participants p
                   WHERE p.event_id = ? AND p.status = 'confirmed'
                   AND NOT EXISTS (SELECT 1 FROM assignments a WHERE a.event_id = p.event_id AND a.giver_id = p.id)
                   ORDER BY p.confirmed_at""", event_id)


def swap_candidate_people(event, latecomer):
    """People an admin could ask to swap. Names only: nothing here reveals who
    anyone is buying for."""
    loop = loop_for(event["id"])
    bought = {r["id"] for r in all_("SELECT id FROM participants WHERE event_id = ? AND bought_at IS NOT NULL",
                                    event["id"])}
    ids = swap_candidates(loop, latecomer["id"], bought, exclusion_pairs(event["id"]))
    if not ids:
        return []
    pending = {r["giver_id"] for r in all_("""SELECT giver_id FROM swap_requests WHERE event_id = ?
                                              AND latecomer_id = ? AND status = 'pending'""",
                                           event["id"], latecomer["id"])}
    marks = ",".join("?" * len(ids))
    people = all_(f"SELECT * FROM participants WHERE id IN ({marks}) ORDER BY lower(name)", *ids)
    return [dict(p, asked=p["id"] in pending) for p in people]


def ask_to_swap(event, latecomer, giver, asked_by):
    already = one("""SELECT 1 AS x FROM swap_requests WHERE event_id = ? AND latecomer_id = ? AND giver_id = ?
                     AND status = 'pending'""", event["id"], latecomer["id"], giver["id"])
    if already:
        return False
    token = new_token()
    run("""INSERT INTO swap_requests (event_id, latecomer_id, giver_id, token, created_at)
           VALUES (?,?,?,?,?)""", event["id"], latecomer["id"], giver["id"], _hash(token), timeutil.now_iso())
    try:
        mail.send(giver["email"], "Quick favour from the elves? 🧝", "swap_request", event=event, participant=giver,
                  kind="swap_request", latecomer=latecomer, asked_by=asked_by, url=link(f"/swap/{token}"))
    except mail.MailError:
        # Otherwise it sits 'pending' forever: never seen, and can't be asked again.
        run("DELETE FROM swap_requests WHERE token = ?", _hash(token))
        raise
    return True


def swap_request(token):
    return one("SELECT * FROM swap_requests WHERE token = ?", _hash(token))


def answer_swap(req, accept):
    """Returns 'accepted', 'declined', or a reason it can't happen any more."""
    if not accept:
        done = run("UPDATE swap_requests SET status = 'declined', resolved_at = ? WHERE id = ? AND status = 'pending'",
                   timeutil.now_iso(), req["id"]).rowcount
        return "declined" if done else "already"
    stamp = timeutil.now_iso()
    with transaction():
        req = one("SELECT * FROM swap_requests WHERE id = ?", req["id"])
        if req["status"] != "pending":
            return "already"
        giver, latecomer = participant(req["giver_id"]), participant(req["latecomer_id"])
        loop = loop_for(req["event_id"])
        stale = (latecomer["status"] != "confirmed" or latecomer["id"] in loop or giver["bought_at"]
                 or giver["id"] not in swap_candidates(loop, latecomer["id"], set(), exclusion_pairs(req["event_id"])))
        if stale:
            run("UPDATE swap_requests SET status = 'void', resolved_at = ? WHERE id = ?", stamp, req["id"])
            return "stale"
        new = splice_in(loop, giver["id"], latecomer["id"])
        run("UPDATE assignments SET recipient_id = ?, assigned_at = ? WHERE event_id = ? AND giver_id = ?",
            latecomer["id"], stamp, req["event_id"], giver["id"])
        run("INSERT INTO assignments (event_id, giver_id, recipient_id, assigned_at) VALUES (?,?,?,?)",
            req["event_id"], latecomer["id"], new[latecomer["id"]], stamp)
        # The giver's old Q&A thread belongs to a pairing that no longer exists.
        run("DELETE FROM messages WHERE event_id = ? AND giver_id = ?", req["event_id"], giver["id"])
        run("UPDATE swap_requests SET status = 'accepted', resolved_at = ? WHERE id = ?", stamp, req["id"])
        # Others asked to help this latecomer get a "sorted, thanks" note, so
        # nobody is left wondering whether they still need to answer.
        also_asked = [r["giver_id"] for r in all_("""SELECT giver_id FROM swap_requests WHERE event_id = ?
                                                     AND latecomer_id = ? AND giver_id != ? AND status = 'pending'""",
                                                  req["event_id"], latecomer["id"], giver["id"])]
        run("""UPDATE swap_requests SET status = 'void', resolved_at = ?
               WHERE event_id = ? AND (latecomer_id = ? OR giver_id = ?) AND status = 'pending'""",
            stamp, req["event_id"], latecomer["id"], giver["id"])
    deliver_in_background(req["event_id"])  # a slow mail service mustn't time out the page
    in_background(_tell_swap_done, req["event_id"], latecomer["id"], also_asked)
    return "accepted"


def _tell_swap_done(event_id, latecomer_id, also_asked):
    """After a yes: thank the others who were asked, and tell the organisers the
    latecomer is in. Neither email says who swapped."""
    event, latecomer = event_by_id(event_id), participant(latecomer_id)
    for giver_id in also_asked:
        p = participant(giver_id)
        if not p or p["status"] != "confirmed":
            continue
        try:
            mail.send(p["email"], "All sorted, thank you 🧝", "swap_sorted", event=event, participant=p,
                      kind="swap_sorted", latecomer=latecomer, url=plink(p))
        except mail.MailError:
            current_app.logger.exception("swap-sorted email failed for participant %s", giver_id)
    _notify_admins(event, f"{latecomer['name'] or latecomer['email']} is in the draw 🎉", "admin_latecomer_in",
                   "admin_latecomer_in", latecomer=latecomer, url=link(f"/admin/e/{event['slug']}"))


def remove_participant(event, p):
    """Take someone out. After the draw, their Santa takes over their recipient,
    so only one other person's assignment changes."""
    with transaction():
        loop = loop_for(event["id"])
        if p["id"] in loop:
            if len(loop) <= 3:
                raise DrawError("There'd be fewer than three people left in the draw.")
            bought = {r["id"] for r in all_("SELECT id FROM participants WHERE event_id = ? AND bought_at IS NOT NULL",
                                            event["id"])}
            kept = splice_out_keeping_rules(loop, p["id"], exclusion_pairs(event["id"]), bought)
            if kept:
                new, changed = kept
            else:
                # Everyone who could move has already bought. Telling the organiser
                # would hint at who had whom, so the rule gives way quietly.
                current_app.logger.warning("removal in event %s broke a never-match rule", event["id"])
                new, santa = splice_out(loop, p["id"])
                changed = [santa]
            santa = changed[0]
            stamp = timeutil.now_iso()
            run("DELETE FROM assignments WHERE event_id = ? AND giver_id = ?", event["id"], p["id"])
            for giver in changed:
                run("UPDATE assignments SET recipient_id = ?, assigned_at = ? WHERE event_id = ? AND giver_id = ?",
                    new[giver], stamp, event["id"], giver)
            run("UPDATE participants SET bought_at = NULL WHERE id = ?", santa)
            run("DELETE FROM messages WHERE event_id = ? AND (giver_id = ? OR recipient_id = ?)",
                event["id"], p["id"], p["id"])
            for giver in changed[1:]:  # their old Q&A threads belong to pairings that no longer exist
                run("DELETE FROM messages WHERE event_id = ? AND giver_id = ?", event["id"], giver)
        run("DELETE FROM exclusions WHERE event_id = ? AND (a_id = ? OR b_id = ?)", event["id"], p["id"], p["id"])
        run("UPDATE swap_requests SET status = 'void' WHERE event_id = ? AND (latecomer_id = ? OR giver_id = ?) "
            "AND status = 'pending'", event["id"], p["id"], p["id"])
        run(f"UPDATE participants SET status = 'removed', {PRIVATE_DETAILS} WHERE id = ?", p["id"])
    deliver_in_background(event["id"])  # a slow mail service mustn't time out the page


def santa_has_bought(event, p):
    """For the admin's 'are you sure' only. Says yes/no, never who."""
    s = santa_of(p)
    return bool(s and s["bought_at"])


def purge_personal_data(event):
    """After the party: keep who took part, drop everything else, including
    who bought for whom and the record of which emails went where."""
    with transaction():
        run(f"UPDATE participants SET {PRIVATE_DETAILS} WHERE event_id = ?", event["id"])
        for table in ("messages", "assignments", "swap_requests", "email_log"):
            run(f"DELETE FROM {table} WHERE event_id = ?", event["id"])
        run("UPDATE events SET wiped_at = ? WHERE id = ?", timeutil.now_iso(), event["id"])


def delete_event(event):
    with transaction():
        for table in ("assignments", "exclusions", "messages", "swap_requests", "email_log", "event_admins"):
            run(f"DELETE FROM {table} WHERE event_id = ?", event["id"])
        run("DELETE FROM participants WHERE event_id = ?", event["id"])
        run("DELETE FROM events WHERE id = ?", event["id"])


def nudge(event, p):
    """An admin's manual 'go on then' reminder."""
    if p["status"] == "invited":
        send_invite(event, p, reminder=True)
    elif p["status"] == "pending":
        mail.send(p["email"], f"Psst, you're not quite in yet: {event['title']} ✨", "confirm", event=event,
                  participant=p, kind="confirm_reminder", reminder=True, url=plink(p))
    elif p["status"] == "confirmed" and event["status"] == "drawn" and not p["bought_at"]:
        send_buy_reminder(event, p, "buy_nudge")


def resend_link(event, p):
    """Send someone the right email for where they are, with their link."""
    if p["status"] == "invited":
        send_invite(event, p)
    elif p["status"] == "pending":
        mail.send(p["email"], f"Nearly there: confirm your spot in {event['title']} ✨", "confirm", event=event,
                  participant=p, kind="confirm", url=plink(p))
    elif p["status"] == "confirmed" and p["id"] in loop_for(event["id"]):
        send_assignment(event, p)
    elif p["status"] == "confirmed":
        mail.send(p["email"], f"Your {event['title']} link 🎁", "your_link", event=event, participant=p,
                  kind="your_link", url=plink(p))


def send_buy_reminder(event, p, kind):
    days = max(0, int(timeutil.days_until(event["exchange_at"]) + 0.5))
    mail.send(p["email"], buy_subject(days), "buy_reminder", event=event, participant=p, kind=kind, days=days,
              url=plink(p), bought_url=plink(p, "/bought"))


def buy_subject(days):
    if days <= 1:
        return "🚨 Tomorrow's the big day. Got the gift?"
    if days <= 3:
        return f"⏰ {days} days to go. The elves are getting twitchy"
    if days <= 7:
        return "🎄 One week left to find the perfect present"
    return f"🛍️ {days} days until the gift swap. Bought anything yet?"


def _cell(value):
    """Spreadsheets run cells that start like a formula. Names are typed by participants."""
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def export_rows(event):
    loop = loop_for(event["id"])
    rows = [("Name", "Email", "Status", "In the draw", "Bought")]
    for p in participants(event["id"]):
        rows.append((_cell(p["name"]), _cell(p["email"]), p["status"], "yes" if p["id"] in loop else "no",
                     "yes" if p["bought_at"] and p["id"] in loop else "no"))
    return rows


__all__ = ["DrawError", "LimitReached"]
