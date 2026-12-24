"""Secret Santa: a festive, passwordless gift exchange for workplaces."""
import hashlib
import hmac
import os
import secrets
from pathlib import Path

import click
from dotenv import load_dotenv
from flask import Flask, abort, current_app, request, session, url_for
from markupsafe import escape

from . import db, timeutil


def _split(value):
    return {v.strip().lower().lstrip("@") for v in (value or "").split(",") if v.strip()}


def create_app(test_config=None):
    load_dotenv(Path.home() / ".config/secret-santa/secret.env")
    load_dotenv()

    app = Flask(__name__, instance_relative_config=True)
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY") or _dev_secret(app),
        DATABASE=os.environ.get("DATABASE", str(Path(app.instance_path) / "santa.db")),
        BASE_URL=os.environ.get("BASE_URL", "http://localhost:5000"),
        MAIL_BACKEND=os.environ.get("MAIL_BACKEND", "outbox"),
        MAIL_FROM=os.environ.get("MAIL_FROM", "Secret Santa <santa@example.com>"),
        RESEND_API_KEY=os.environ.get("RESEND_API_KEY", ""),
        MAIL_COPY_OUTBOX=os.environ.get("MAIL_COPY_OUTBOX") == "1",
        CREATOR_EMAILS=_split(os.environ.get("CREATOR_EMAILS", "")),
        CREATOR_DOMAINS=_split(os.environ.get("CREATOR_DOMAINS", "")),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("BASE_URL", "").startswith("https"),
        PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 7,
        MAX_CONTENT_LENGTH=256 * 1024,
    )
    if test_config:
        app.config.update(test_config)
    if app.config["MAIL_BACKEND"] != "outbox" and not os.environ.get("SECRET_KEY") and not test_config:
        # Every personal link is derived from SECRET_KEY. A stand-in key would
        # quietly break all of them, including the ones in resent emails.
        raise RuntimeError("SECRET_KEY must be set when sending real email.")

    db.init_db(app.config["DATABASE"])
    app.teardown_appcontext(db.close_db)
    from .services import migrate_tokens
    migrate_tokens(app)

    from .routes import admin, public
    app.register_blueprint(public.bp)
    app.register_blueprint(admin.bp)

    _template_helpers(app)
    _security(app)

    from flask import render_template
    from werkzeug.exceptions import HTTPException

    @app.errorhandler(HTTPException)
    def http_error(exc):
        headings = {404: "This sleigh has no driver", 403: "Elves only, sorry", 400: "That didn't quite work"}
        default = "We couldn't find that page. If you followed a link from an email, it may have expired."
        message = exc.description if exc.code != 404 else default
        token = (request.view_args or {}).get("token")
        back = url_for("public.me", token=token) if request.path.startswith("/p/") and token else None
        return render_template("error.html", code=exc.code, heading=headings.get(exc.code, "Something went wrong"),
                               message=message, back=back), exc.code

    # Development only, and never with real mail or an https site.
    if (app.config["MAIL_BACKEND"] == "outbox" and os.environ.get("DEV_TOOLS") == "1"
            and not app.config["BASE_URL"].startswith("https")):
        @app.route("/dev/outbox")
        @app.route("/dev/outbox/<name>")
        def dev_outbox(name=None):
            """Development only: read the emails that would have been sent."""
            folder = Path(app.instance_path) / "outbox"
            files = sorted(folder.glob("*.html"), reverse=True) if folder.exists() else []
            if name:
                return (folder / Path(name).name).read_text(encoding="utf-8")
            items = "".join(f'<li><a href="/dev/outbox/{escape(f.name)}">'
                            f'{escape(f.read_text(encoding="utf-8").splitlines()[0][5:-4])}</a></li>'
                            for f in files[:200])
            return f"<!doctype html><title>Outbox</title><ul style='font:15px/1.8 sans-serif'>{items}</ul>"

    @app.cli.command("tick")
    def tick_command():
        """Run the draw, reminders and nudges that are due."""
        from .reminders import tick
        tick()

    @app.cli.command("backup")
    @click.option("--keep", default=14, help="How many daily copies to keep.")
    def backup_command(keep):
        """Copy the database to instance/backups (safe while the site is running)."""
        import sqlite3
        folder = Path(app.config["DATABASE"]).parent / "backups"
        folder.mkdir(mode=0o700, exist_ok=True)
        target = folder / f"santa-{timeutil.now():%Y%m%d}.db"
        src, dst = sqlite3.connect(app.config["DATABASE"]), sqlite3.connect(target)
        with dst:
            src.backup(dst)
        src.close(), dst.close()
        target.chmod(0o600)
        for old in sorted(folder.glob("santa-*.db"))[:-keep]:
            old.unlink()
        click.echo(f"Backed up to {target}")

    @app.cli.command("add-creator")
    @click.argument("email")
    def add_creator(email):
        """Print how to allow an email to create events."""
        click.echo(f"Add {email} to CREATOR_EMAILS (comma-separated) in the server's env file.")

    return app


def _dev_secret(app):
    path = Path(app.instance_path) / "secret_key"
    if not path.exists():
        path.write_text(secrets.token_hex(32))
        path.chmod(0o600)
    return path.read_text().strip()


def _template_helpers(app):
    from . import services

    app.jinja_env.filters["nice"] = timeutil.nice
    app.jinja_env.filters["day"] = lambda v: timeutil.nice(v, with_time=False)
    app.jinja_env.filters["first_name"] = lambda n: (n or "").split(" ")[0] or "there"

    # Globals rather than a context processor so imported macros can see them too.
    app.jinja_env.globals.update(
        csrf_token=csrf_token,
        money=lambda e: f"{e['currency']}{e['budget']}",
        phase=services.event_phase,
        now_iso=timeutil.now_iso,
        days_until=timeutil.days_until,
        ptoken=services.ptoken,
    )


def csrf_token():
    link_bound = _link_csrf()
    if link_bound:
        return link_bound
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


def _link_csrf():
    """On personal-link pages the link itself is the secret, so the form token
    is derived from it rather than kept in a cookie. In-app browsers that drop
    cookies, or an organiser signing in (which resets the session), then can't
    turn someone's "I've bought it" into a 'stale form' error."""
    token = (request.view_args or {}).get("token")
    if request.blueprint != "public" or not token:
        return None
    key = current_app.config["SECRET_KEY"].encode()
    return hmac.new(key, f"csrf:{request.path.split('/')[1]}:{token}".encode(), hashlib.sha256).hexdigest()[:32]


def _security(app):
    @app.before_request
    def check_csrf():
        if request.method == "POST" and request.endpoint is not None:
            sent = request.form.get("csrf") or request.headers.get("X-CSRF")
            expected = _link_csrf() or session.get("csrf", "")
            if not sent or not secrets.compare_digest(sent, expected):
                abort(400, "This form has gone stale. Go back, refresh the page and try again.")

    @app.after_request
    def headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' https://fonts.googleapis.com 'unsafe-inline'; "
            "font-src https://fonts.gstatic.com; img-src 'self' data:; script-src 'self'; "
            "form-action 'self'; frame-ancestors 'none'",
        )
        if request.path.startswith(("/p/", "/swap/", "/admin", "/join/", "/lost")):
            resp.headers["Cache-Control"] = "no-store"
        if app.config["BASE_URL"].startswith("https"):
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return resp


def client_ip():
    """The visitor's IP. Behind Cloudflare and a reverse proxy, remote_addr is the proxy."""
    return (request.headers.get("CF-Connecting-IP")
            or request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
            or request.remote_addr or "unknown")


# An address this browser has proved it owns (by signing in, or by opening a
# personal link). It prefills the email boxes so autofill tools that "help" with
# a personal address don't get the chance. Not secret, and never trusted: it is
# only ever a starting value that the person can change.
KNOWN_EMAIL_COOKIE = "known_email"
KNOWN_EMAIL_DAYS = 400  # Chrome's cap on cookie lifetime


def remembered_email():
    from .services import clean_email
    return clean_email(request.cookies.get(KNOWN_EMAIL_COOKIE)) or ""


def remember_email(response, email):
    response.set_cookie(KNOWN_EMAIL_COOKIE, email, max_age=KNOWN_EMAIL_DAYS * 24 * 3600, httponly=True,
                        samesite="Lax", secure=current_app.config["SESSION_COOKIE_SECURE"])
    return response


def forget_email(response):
    response.delete_cookie(KNOWN_EMAIL_COOKIE, httponly=True, samesite="Lax",
                           secure=current_app.config["SESSION_COOKIE_SECURE"])
    return response
