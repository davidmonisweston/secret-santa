"""Organiser pages. Sign in by emailed link; never shows who buys for whom."""
import csv
import io
from datetime import timedelta
from functools import wraps

from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, session, url_for

from .. import services as s
from .. import client_ip, forget_email, remember_email, remembered_email, timeutil
from ..db import all_
from ..draw import DrawError

bp = Blueprint("admin", __name__, url_prefix="/admin")


def signed_in(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        g.email = session.get("admin_email")
        if not g.email:
            return redirect(url_for(".login", next=request.path))
        return view(*args, **kwargs)
    return wrapper


def event_view(min_role="viewer"):
    """Load the event in the URL and check this admin's role on it."""
    rank = {"viewer": 0, "editor": 1, "owner": 2}

    def deco(view):
        @wraps(view)
        @signed_in
        def wrapper(slug, *args, **kwargs):
            event = s.event_by_slug(slug)
            if not event:
                abort(404)
            role = s.admin_role(event["id"], g.email)
            if role is None or rank[role] < rank[min_role]:
                abort(403, "You're not an organiser of this one with permission to do that.")
            g.event, g.role = event, role
            return view(event, *args, **kwargs)
        return wrapper
    return deco


def back(event, anchor=""):
    return redirect(url_for(".event", slug=event["slug"]) + anchor)


# ---------------------------------------------------------------- sign-in

def _safe_next(value):
    """Only ever bounce back to an organiser page on this site."""
    return value if value and value.startswith("/admin/") and not value.startswith("//") else None


@bp.route("/login", methods=["GET", "POST"])
def login():
    sent = False
    if request.method == "POST":
        if not s.rate_ok(f"login-ip:{client_ip()}", 30, 3600):
            return render_template("error.html", code=429, heading="Whoa there, Rudolph 🦌",
                                   message="That's a lot of sign-in requests. Try again in a little while."), 429
        email = s.clean_email(request.form.get("email"))
        if email:
            session["login_next"] = _safe_next(request.form.get("next"))
            s.send_login_link_in_background(email)
        sent = True
    return render_template("admin/login.html", sent=sent, next=_safe_next(request.args.get("next")),
                           remembered=remembered_email())


@bp.route("/login/<token>")
def login_link(token):
    # Shows a button rather than signing in on GET, so mail scanners can't burn the link.
    return render_template("admin/login_confirm.html", token=token)


@bp.route("/login/<token>", methods=["POST"])
def login_use(token):
    email = s.use_login_token(token)
    if not email:
        return render_template("admin/login.html", sent=False, expired=True), 400
    destination = _safe_next(session.get("login_next"))
    session.clear()
    session.permanent = True
    session["admin_email"] = email
    return remember_email(redirect(destination or url_for(".dashboard")), email)


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    # Signing out also forgets the address, in case this is a shared computer.
    return forget_email(redirect(url_for("public.home")))


# ---------------------------------------------------------------- events

@bp.route("/")
@signed_in
def dashboard():
    events = all_("""SELECT e.*, a.role,
                     (SELECT count(*) FROM participants p WHERE p.event_id = e.id AND p.status = 'confirmed') AS confirmed
                     FROM events e JOIN event_admins a ON a.event_id = e.id
                     WHERE a.email = ? ORDER BY e.exchange_at DESC""", g.email)
    mine = {e["id"]: s.my_participation(e, g.email) for e in events}
    return render_template("admin/dashboard.html", events=events, mine=mine, can_create=s.is_creator(g.email))


def read_event_form(form):
    f = {k: form.get(k, "").strip() for k in s.EVENT_FIELDS}
    f["reveal_santas"] = 1 if form.get("reveal_santas") else 0
    f["budget"] = f["budget"].lstrip("£$€") or "15"
    f["currency"] = f["currency"] or "£"
    try:
        f["wipe_after_days"] = int(f["wipe_after_days"] or 0)
        # Not so soon after the swap that the thank-you notes vanish before they're read.
        f["wipe_after_days"] = 0 if f["wipe_after_days"] <= 0 else max(7, min(365, f["wipe_after_days"]))
    except ValueError:
        f["wipe_after_days"] = 0
    errors = {}
    for key in ("org_name", "title"):
        if not f[key]:
            errors[key] = "This one's needed."
    for key in ("draw_at", "exchange_at"):
        try:
            f[key] = timeutil.from_local_input(f[key])
        except ValueError:
            errors[key] = "Pick a date and time."
    if not errors and timeutil.parse(f["draw_at"]) >= timeutil.parse(f["exchange_at"]):
        errors["draw_at"] = "The draw has to happen before the gift swap."
    if not f["guidelines"]:
        f["guidelines"] = s.DEFAULT_GUIDELINES
    return f, errors


@bp.route("/new", methods=["GET", "POST"])
@signed_in
def new_event():
    if not s.is_creator(g.email):
        abort(403, "Only approved organisers can start a new exchange. Ask the site owner to add you.")
    f, errors = {"guidelines": s.DEFAULT_GUIDELINES, "budget": "15", "currency": "£", "reveal_santas": 1,
                 "wipe_after_days": 30, "taking_part": 1}, {}
    if request.method == "POST":
        f, errors = read_event_form(request.form)
        if not errors and _in_the_past(f["draw_at"]):
            errors["draw_at"] = "That's in the past. The draw would happen straight away."
        if not errors:
            event = s.create_event(f, g.email, taking_part=bool(request.form.get("taking_part")))
            flash("created")
            return redirect(url_for(".event", slug=event["slug"]))
        f = dict(request.form, reveal_santas=1 if request.form.get("reveal_santas") else 0)
    return render_template("admin/event_form.html", f=f, errors=errors, event=None)


@bp.route("/e/<slug>")
@event_view()
def event(event):
    people = s.participants(event["id"])
    stats = {k: sum(1 for p in people if p["status"] == k) for k in ("invited", "pending", "confirmed", "declined")}
    in_loop = s.loop_for(event["id"])
    stats["bought"] = sum(1 for p in people if p["bought_at"] and p["id"] in in_loop)
    stats["in_draw"] = len(in_loop)
    sends = {r["participant_id"]: r for r in all_(
        """SELECT participant_id, count(*) AS n, max(sent_at) AS last FROM email_log
           WHERE event_id = ? AND kind IN ('invite', 'invite_reminder', 'confirm', 'confirm_reminder')
           GROUP BY participant_id""", event["id"])}
    late = s.latecomers(event["id"]) if event["status"] == "drawn" else []
    signup_url = s.link(url_for("public.join", token=event["signup_token"]))
    return render_template(
        "admin/event.html", event=event, role=g.role, people=people, stats=stats, sends=sends,
        in_loop=in_loop, exclusions=s.exclusions_named(event["id"]), admins=s.admins_of(event["id"]),
        latecomers=[dict(l, candidates=s.swap_candidate_people(event, l)) for l in late],
        signup_url=signup_url, me=s.my_participation(event, g.email),
        invite_text=render_template("admin/_invite_text.txt", event=event, signup_url=signup_url).strip(),
        unsent=[p for p in people if p["status"] == "invited" and not p["invited_at"]],
    )


@bp.route("/e/<slug>/export.csv")
@event_view()
def export(event):
    buf = io.StringIO()
    csv.writer(buf).writerows(s.export_rows(event))
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={event['slug']}-people.csv"})


def _in_the_past(value):
    return timeutil.parse(value) < timeutil.now() + timedelta(minutes=5)


@bp.route("/e/<slug>/edit", methods=["GET", "POST"])
@event_view("editor")
def edit_event(event):
    f, errors, ask = dict(event), {}, None
    f["draw_at"], f["exchange_at"] = timeutil.to_local_input(event["draw_at"]), timeutil.to_local_input(event["exchange_at"])
    if request.method == "POST":
        f, errors = read_event_form(request.form)
        if event["status"] == "drawn" and f["draw_at"] != event["draw_at"]:
            errors["draw_at"] = "Names are already drawn, so the draw date can't change."
        if event["status"] == "drawn" and f["reveal_santas"] != event["reveal_santas"]:
            # People asked questions and chose gifts believing one or the other.
            errors["reveal_santas"] = "Names are already drawn, so this can't change now."
        elif not errors and f["draw_at"] != event["draw_at"] and _in_the_past(f["draw_at"]):
            # The next tick would draw at once, and count out everyone who hasn't answered yet.
            errors["draw_at"] = "That's in the past. To draw now, use the Draw now button."
        changes = [] if errors else s.plan_changes(event, f)
        tell = request.form.get("tell_everyone")
        if not errors and (not changes or tell in ("yes", "no")):
            s.update_event(event, f, tell_everyone=tell == "yes")
            flash("saved")
            return back(event)
        if changes:
            # Ask before emailing everyone: nothing is saved until they choose.
            ask = {"changes": changes, "people": len(s.participants(event["id"], "confirmed"))}
        f = dict(request.form, reveal_santas=1 if request.form.get("reveal_santas") else 0)
    return render_template("admin/event_form.html", f=f, errors=errors, event=event, ask=ask)


@bp.route("/e/<slug>/invite", methods=["POST"])
@event_view("editor")
def invite(event):
    if s.event_phase(event) == "wrapped":
        abort(400, "This exchange has finished.")
    people = s.parse_people(request.form.get("emails"))
    bad = [e for e in people if not s.domain_allowed(event, e)]
    emails = [e for e in people if e not in bad]
    added, skipped, reminded = s.invite_emails(event, emails, send_now=bool(request.form.get("send_now")), names=people)
    flash(("invited", len(added), len(skipped), len(bad), len(reminded)))
    unsent = [p["email"] for p in s.participants(event["id"], "invited") if p["email"] in added and not p["invited_at"]]
    if request.form.get("send_now") and unsent:
        flash(("error", f"{len(unsent)} invite(s) couldn't be sent yet. Use 'Send invites' in a minute: {', '.join(unsent)}"))
    if bad:
        flash(("error", f"Not invited, as they're not {event['allowed_domains']} addresses: {', '.join(bad)}"))
    return back(event, "#people")


@bp.route("/e/<slug>/send-invites", methods=["POST"])
@event_view("editor")
def send_invites(event):
    failed = 0
    for p in s.participants(event["id"], "invited"):
        if not p["invited_at"]:
            try:
                s.send_invite(event, p)
            except s.mail.MailError:
                failed += 1
    flash(("error", f"{failed} invite(s) couldn't be sent. Try again in a minute.") if failed else "sent")
    return back(event, "#people")


def _person(event, pid):
    p = s.participant_in_event(event, pid)
    if not p:
        abort(404)
    return p


@bp.route("/e/<slug>/p/<int:pid>/nudge", methods=["POST"])
@event_view("editor")
def nudge(event, pid):
    p = _person(event, pid)
    try:
        if p["status"] == "invited" and not p["invited_at"]:
            s.send_invite(event, p)
        else:
            s.nudge(event, p)
        flash(("nudged", p["name"] or p["email"]))
    except s.mail.MailError:
        flash(("error", "That email couldn't be sent. Try again in a minute."))
    return back(event, "#people")


@bp.route("/e/<slug>/p/<int:pid>/resend", methods=["POST"])
@event_view("editor")
def resend(event, pid):
    p = _person(event, pid)
    try:
        s.resend_link(event, p)
        flash(("resent", p["name"] or p["email"]))
    except s.mail.MailError:
        flash(("error", "That email couldn't be sent. Try again in a minute."))
    return back(event, "#people")


@bp.route("/e/<slug>/p/<int:pid>/person", methods=["GET", "POST"])
@event_view("editor")
def person(event, pid):
    """Fix someone's name or email, and see which emails they've been sent."""
    p = _person(event, pid)
    errors = {}
    if request.method == "POST":
        name = request.form.get("name", "").strip()[:80]
        email = s.clean_email(request.form.get("email"))
        if not email:
            errors["email"] = "That email address doesn't look right."
        elif not name and p["status"] == "confirmed":
            errors["name"] = "They're in the draw, so their gift tag needs a name."
        else:
            try:
                s.admin_edit_person(event, p, name, email)
                flash("saved")
                return back(event, "#people")
            except ValueError as exc:
                errors["email"] = str(exc)
    return render_template("admin/person.html", event=event, p=p, errors=errors, history=s.email_history(p, for_organisers=True))


@bp.route("/e/<slug>/p/<int:pid>/remove", methods=["GET", "POST"])
@event_view("editor")
def remove(event, pid):
    p = _person(event, pid)
    in_draw = p["id"] in s.loop_for(event["id"])
    if request.method == "POST":
        try:
            s.remove_participant(event, p)
            flash(("removed", p["name"] or p["email"]))
        except DrawError as exc:
            flash(("error", str(exc)))
        return back(event, "#people")
    return render_template("admin/remove.html", event=event, p=p, in_draw=in_draw,
                           santa_bought=in_draw and s.santa_has_bought(event, p))


@bp.route("/e/<slug>/remove-selected", methods=["POST"])
@event_view("editor")
def remove_selected(event):
    removed, problems = 0, []
    for pid in request.form.getlist("pid"):
        p = s.participant_in_event(event, pid)
        if not p:
            continue
        try:
            s.remove_participant(event, p)
            removed += 1
        except DrawError as exc:
            problems.append(str(exc))
            break
    flash(("removed_many", removed) if not problems else ("error", f"Removed {removed}, then stopped: {problems[0]}"))
    return back(event, "#people")


@bp.route("/e/<slug>/exclusions", methods=["POST"])
@event_view("editor")
def exclusions(event):
    if s.event_phase(event) != "signup":
        # The page hides the form by now; a new rule couldn't change who already has whom.
        abort(400, "Names are already drawn, so the never-match rules are fixed.")
    if request.form.get("remove"):
        try:
            s.remove_exclusion(event, int(request.form["remove"]))
        except ValueError:
            pass
    else:
        s.add_exclusion(event, request.form.get("a"), request.form.get("b"))
    return back(event, "#rules")


@bp.route("/e/<slug>/draw", methods=["POST"])
@event_view("editor")
def draw(event):
    try:
        n = s.run_draw(event)
        s.deliver_in_background(event["id"])
        flash(("drawn", n))
    except DrawError as exc:
        flash(("error", str(exc)))
    return back(event)


@bp.route("/e/<slug>/latecomer/<int:lid>/ask/<int:gid>", methods=["POST"])
@event_view("editor")
def ask_swap(event, lid, gid):
    late = _person(event, lid)
    ok_ids = {c["id"] for c in s.swap_candidate_people(event, late)}
    if gid not in ok_ids:
        flash(("error", "They can't swap any more (they may have already bought). Try someone else."))
    else:
        giver = s.participant(gid)
        try:
            if s.ask_to_swap(event, late, giver, g.email):
                flash(("asked", giver["name"]))
        except s.mail.MailError:
            flash(("error", "That email couldn't be sent. Try again in a minute."))
    return back(event, "#latecomers")


@bp.route("/e/<slug>/taking-part", methods=["POST"])
@event_view()
def taking_part(event):
    """Any organiser can opt themselves in or out of the gift swap."""
    p = s.set_taking_part(event, g.email, request.form.get("yes") == "1")
    if request.form.get("yes") == "1":
        flash(("taking_part", s.ptoken(p)))
    else:
        flash("not_taking_part")
    return back(event, "#organisers")


@bp.route("/e/<slug>/admins", methods=["POST"])
@event_view("owner")
def admins(event):
    if request.form.get("remove"):
        try:
            s.remove_admin(event, int(request.form["remove"]))
        except ValueError:
            pass
    elif request.form.get("make_owner"):
        try:
            if s.transfer_ownership(event, g.email, int(request.form["make_owner"])):
                flash("owner_transferred")
        except ValueError:
            pass
    else:
        email = s.clean_email(request.form.get("email"))
        role = request.form.get("role") if request.form.get("role") in ("editor", "viewer") else "viewer"
        if email:
            try:
                s.add_admin(event, email, role, g.email, taking_part=bool(request.form.get("taking_part")))
                flash(("admin_added", email))
            except ValueError as exc:
                flash(("error", str(exc)))
    return back(event, "#organisers")


@bp.route("/e/<slug>/purge", methods=["POST"])
@event_view("owner")
def purge(event):
    if request.form.get("confirm") == event["slug"]:
        s.purge_personal_data(event)
        flash("purged")
    else:
        flash(("error", "Type the event's short name exactly to confirm."))
    return back(event, "#danger")


@bp.route("/e/<slug>/delete", methods=["POST"])
@event_view("owner")
def delete(event):
    if request.form.get("confirm") == event["slug"]:
        s.delete_event(event)
        return redirect(url_for(".dashboard"))
    flash(("error", "Type the event's short name exactly to confirm."))
    return back(event, "#danger")
