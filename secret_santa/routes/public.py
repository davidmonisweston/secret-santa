"""Pages for participants: the sign-up link, their personal page, swaps."""
from datetime import timedelta
from urllib.parse import urlparse

from flask import Blueprint, Response, abort, flash, make_response, redirect, render_template, request, url_for

from .. import services as s
from .. import client_ip, remember_email, remembered_email, timeutil
from ..db import all_

bp = Blueprint("public", __name__)


def read_details(form):
    """Validate the 'about you' form. Returns (details, errors)."""
    d = {
        "name": form.get("name", "").strip()[:80],
        "likes": form.get("likes", "").strip()[:1000],
        "dislikes": form.get("dislikes", "").strip()[:1000],
        "wishlist_url": form.get("wishlist_url", "").strip()[:500],
        "sizes": form.get("sizes", "").strip()[:200],
        "delivery": "home" if form.get("delivery") == "home" else "venue",
        "address": form.get("address", "").strip()[:500],
    }
    errors = {}
    if not d["name"]:
        errors["name"] = "We need a name for the gift tag."
    if d["wishlist_url"]:
        if "://" not in d["wishlist_url"]:
            d["wishlist_url"] = "https://" + d["wishlist_url"]
        parsed = urlparse(d["wishlist_url"])
        if parsed.scheme not in ("http", "https") or "." not in parsed.netloc:
            errors["wishlist_url"] = "That doesn't look like a web link."
    if d["delivery"] == "home" and len(d["address"]) < 8:
        errors["address"] = "Add your full address and postcode, or pick the office drop-off instead."
    if d["delivery"] == "venue":
        d["address"] = ""
    return d, errors



def too_many(what):
    return render_template("error.html", code=429, heading="Whoa there, Rudolph 🦌",
                           message=f"That's a lot of {what} in a short time. Give it a few minutes and try again."), 429


@bp.route("/")
def home():
    return render_template("home.html")


TICK_STALE_MINUTES = 40  # the tick runs every 15; allow one slow or missed run


@bp.route("/healthz")
def healthz():
    """For an uptime monitor: is the site up, can it read its
    database, and is the tick running happily? Details stay in the server log
    and the alarm emails; this only says yes or no."""
    from ..reminders import read_heartbeat
    all_("SELECT 1 FROM events LIMIT 1")
    beat = read_heartbeat()
    minutes = None if not beat else round((timeutil.now() - timeutil.parse(beat["at"])).total_seconds() / 60)
    if minutes is None or minutes > TICK_STALE_MINUTES:
        body, code = {"ok": False, "reason": "tick not running", "tick_minutes_ago": minutes}, 503
    elif beat["problems"]:
        body, code = {"ok": False, "reason": "tick reported problems", "tick_minutes_ago": minutes}, 503
    else:
        body, code = {"ok": True, "tick_minutes_ago": minutes}, 200
    return body, code, {"Cache-Control": "no-store"}


@bp.route("/join/<token>", methods=["GET", "POST"])
def join(token):
    event = s.one("SELECT * FROM events WHERE signup_token = ?", token)
    if not event:
        abort(404)
    phase = s.event_phase(event)
    if phase == "wrapped":
        return render_template("join_closed.html", event=event)
    details, errors, email = {}, {}, remembered_email()
    if request.method == "POST":
        if request.form.get("website"):
            # Honeypot: only bots fill in the hidden field. Pretend it worked.
            return render_template("check_inbox.html", event=event, email=request.form.get("email", ""))
        details, errors = read_details(request.form)
        email = s.clean_email(request.form.get("email"))
        if not email:
            errors["email"] = "That email address doesn't look right."
        elif not s.domain_allowed(event, email):
            errors["email"] = f"Use your work email ({event['allowed_domains']})."
        # A whole office can share one IP, so the per-IP limit is generous;
        # typos don't count against it, and each address gets its own small allowance.
        if not errors and not (s.rate_ok(f"join-ip:{client_ip()}", 60, 3600)
                               and s.rate_ok(f"join-email:{event['id']}:{email}", 5, 3600)
                               and s.rate_ok(f"join-event:{event['id']}", 120, 3600)):
            return too_many("sign-ups")
        if not errors:
            try:
                s.signup_via_link(event, email, details)
            except s.LimitReached as exc:
                return render_template("error.html", code=429, heading="The sign-up sack is full 🎒",
                                       message=str(exc)), 429
            return render_template("check_inbox.html", event=event, email=email)
        email = request.form.get("email", "")
    return render_template("join.html", event=event, details=details, errors=errors, email=email,
                           count=len(s.participants(event["id"], "confirmed")))


def _participant(token):
    p = s.participant_by_token(token)
    if not p:
        abort(404)
    if p["status"] == "removed":
        abort(Response(render_template("error.html", code=410, heading="You've been taken out of this one",
                                       message="An organiser removed you from this Secret Santa. "
                                               "If that's a mistake, ask them to add you back."), 410))
    return p, s.event_by_id(p["event_id"])


def _me_context(event, p, **extra):
    phase = s.event_phase(event)
    ctx = dict(event=event, p=p, phase=phase, count=len(s.participants(event["id"], "confirmed")))
    recipient = s.recipient_of(p) if p["status"] == "confirmed" else None
    santa = s.santa_of(p) if p["status"] == "confirmed" else None
    if recipient:
        ctx["recipient"] = recipient
        ctx["giver_thread"] = s.thread(event["id"], p["id"], recipient["id"])
    if santa:
        ctx["santa"] = santa
        ctx["recipient_thread"] = s.thread(event["id"], santa["id"], p["id"])
        ctx["reveal"] = phase == "wrapped" and event["reveal_santas"]
    ctx["organisers"] = [a["email"] for a in s.admins_of(event["id"]) if a["role"] != "viewer"]
    ctx.update(extra)
    return ctx


@bp.route("/p/<token>")
def me(token):
    p, event = _participant(token)
    if p["status"] == "pending":
        if s.event_phase(event) == "wrapped":
            return render_template("join_closed.html", event=event)  # a GET changes nothing
        # Mail scanners open links, so locking in needs a real button press.
        return render_template("confirm_signup.html", event=event, p=p)
    # Opening a personal link proves the address, so prefill it next time.
    return remember_email(make_response(render_template("me.html", **_me_context(
        event, p, editing=request.args.get("edit") == "1"))), p["email"])


@bp.route("/p/<token>/confirm", methods=["POST"])
def confirm_signup(token):
    p, event = _participant(token)
    if p["status"] == "pending" and s.event_phase(event) != "wrapped":
        s.confirm(event, p)
        flash("confirmed")
    return redirect(url_for(".me", token=token))


@bp.route("/p/<token>/in", methods=["POST"])
def opt_in(token):
    p, event = _participant(token)
    if s.event_phase(event) == "wrapped":
        return redirect(url_for(".me", token=token))
    details, errors = read_details(request.form)
    if errors:
        return render_template("me.html", **_me_context(event, p, details=details, errors=errors, editing=True)), 400
    if p["status"] == "confirmed":
        s.update_my_details(event, p, details)
        flash("saved")
    else:
        s.confirm(event, p, details)
        flash("confirmed")
    return redirect(url_for(".me", token=token))


@bp.route("/p/<token>/out", methods=["GET", "POST"])
def opt_out(token):
    p, event = _participant(token)
    if request.method != "POST":
        # From the email button: confirm with a click, since mail scanners follow links.
        # Not `== "GET"`: Flask also sends HEAD here, and scanners use it.
        if p["status"] == "declined":
            return redirect(url_for(".me", token=token))
        return render_template("opt_out.html", event=event, p=p)
    if not s.decline_unless_drawn(event, p):
        abort(400, "Names have been drawn, so ask an organiser to take you out.")
    return redirect(url_for(".me", token=token))


@bp.route("/p/<token>/bought", methods=["GET", "POST"])
def bought(token):
    p, event = _participant(token)
    if request.method == "POST":
        if request.form.get("undo"):
            s.unmark_bought(p)
        else:
            s.mark_bought(p)
            flash("bought")
        return redirect(url_for(".me", token=token) + "#your-giftee")
    # A GET from an email link only shows the button: mail scanners follow links.
    return render_template("bought.html", event=event, p=p, recipient=s.recipient_of(p))


@bp.route("/p/<token>/ask", methods=["POST"])
def ask(token):
    p, event = _participant(token)
    recipient = s.recipient_of(p)
    body = request.form.get("body", "").strip()[:600]
    # Anonymous questions can't be blocked by the person receiving them, so keep them few.
    if not s.rate_ok(f"ask:{p['id']}", 5, 86400) or not s.rate_ok(f"msg:{p['id']}", 20, 86400):
        return too_many("messages")
    if recipient and body and s.event_phase(event) != "wrapped":
        s.post_message(event, p, recipient, "giver", "question", body)
        flash("asked")
    return redirect(url_for(".me", token=token) + "#your-giftee")


@bp.route("/p/<token>/reply", methods=["POST"])
def reply(token):
    p, event = _participant(token)
    santa = s.santa_of(p)
    body = request.form.get("body", "").strip()[:600]
    kind = "thanks" if request.form.get("kind") == "thanks" else "answer"
    if not s.rate_ok(f"msg:{p['id']}", 20, 86400):
        return too_many("messages")
    if santa and body:
        s.post_message(event, santa, p, "recipient", kind, body)
        if kind == "thanks":
            s.mark_received(p)
        flash("thanked" if kind == "thanks" else "replied")
    return redirect(url_for(".me", token=token) + "#from-your-santa")


@bp.route("/p/<token>/report/<int:message_id>", methods=["POST"])
def report(token, message_id):
    p, event = _participant(token)
    if s.report_message(event, p, message_id):
        flash("reported")
    return redirect(url_for(".me", token=token))


@bp.route("/p/<token>/received", methods=["POST"])
def received(token):
    p, _event = _participant(token)
    s.mark_received(p)
    flash("received")
    return redirect(url_for(".me", token=token) + "#from-your-santa")


@bp.route("/swap/<token>", methods=["GET", "POST"])
def swap(token):
    req = s.swap_request(token)
    if not req:
        abort(404)
    event = s.event_by_id(req["event_id"])
    giver, latecomer = s.participant(req["giver_id"]), s.participant(req["latecomer_id"])
    outcome = None
    if request.method == "POST":
        outcome = s.answer_swap(req, request.form.get("answer") == "yes")
    elif req["status"] != "pending":
        outcome = "already"
    return render_template("swap.html", event=event, giver=giver, latecomer=latecomer, outcome=outcome)


@bp.route("/lost", methods=["GET", "POST"])
def lost():
    """Resend someone their personal links."""
    sent = False
    if request.method == "POST":
        if not s.rate_ok(f"lost-ip:{client_ip()}", 30, 3600):
            return too_many("requests")
        email = s.clean_email(request.form.get("email"))
        if email:
            rows = all_("""SELECT p.*, e.title FROM participants p JOIN events e ON e.id = p.event_id
                           WHERE p.email = ? AND p.status IN ('invited', 'pending', 'confirmed')""", email)
            recent = s.one("SELECT count(*) AS n FROM email_log WHERE email = ? AND kind = 'lost' AND sent_at > ?",
                           email, timeutil.iso(timeutil.now() - timedelta(hours=1)))["n"]
            if rows and recent < 3:
                s.mail.send(email, "Your Secret Santa links 🔗", "lost", kind="lost",
                            links=[(r["title"], s.plink(r)) for r in rows])
        sent = True
    return render_template("lost.html", sent=sent, remembered=remembered_email())
