import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from secret_santa import create_app, timeutil


@pytest.fixture
def app(tmp_path):
    app = create_app({
        "TESTING": True,
        "DATABASE": str(tmp_path / "test.db"),
        "MAIL_BACKEND": "outbox",
        "BASE_URL": "http://test",
        "CREATOR_EMAILS": {"boss@example.org"},
        "CREATOR_DOMAINS": set(),
        "SECRET_KEY": "test",
    })
    app.instance_path = str(tmp_path)
    timeutil.set_now(datetime(2026, 11, 1, 9, tzinfo=timezone.utc))
    yield app
    timeutil.set_now(None)


@pytest.fixture
def client(app):
    return app.test_client()


class Outbox:
    def __init__(self, app):
        self.folder = Path(app.instance_path) / "outbox"

    def all(self):
        if not self.folder.exists():
            return []
        out = []
        for f in sorted(self.folder.iterdir()):
            head, _, body = f.read_text().partition("\n")
            to, subject = re.match(r"<!-- to: (.*?) \| subject: (.*) -->", head).groups()
            out.append({"to": to, "subject": subject, "html": body})
        return out

    def to(self, email):
        return [m for m in self.all() if m["to"] == email]

    def link(self, email, pattern=r"http://test(/p/[\w-]+)"):
        for m in reversed(self.to(email)):
            found = re.search(pattern, m["html"])
            if found:
                return found.group(1)
        raise AssertionError(f"no link for {email}")


@pytest.fixture
def outbox(app):
    return Outbox(app)


def csrf(client, path="/"):
    client.get(path)
    with client.session_transaction() as sess:
        return sess.get("csrf") or _seed(sess)


def _seed(sess):
    sess["csrf"] = "tok"
    return "tok"


@pytest.fixture
def form(client):
    def post(path, data=None, **kw):
        with client.session_transaction() as sess:
            token = sess.setdefault("csrf", "tok")
        with client.application.test_request_context(path, method="POST"):
            from secret_santa import _link_csrf
            token = _link_csrf() or token  # personal-link pages derive it from the link
        return client.post(path, data={**(data or {}), "csrf": token}, **kw)
    return post


# ---------------------------------------------------------------- mail scanners
# Microsoft 365 (Safe Links) and other filters fetch every link in an email,
# with GET and with HEAD, before and after the person reads it, and sometimes
# follow the links on the page they land on. None of that may change anything.

SCANNED_TABLES = ("events", "event_admins", "participants", "assignments", "exclusions",
                  "messages", "email_log", "login_tokens", "swap_requests")


def _snapshot(app):
    from secret_santa.db import connect
    conn = connect(app.config["DATABASE"])
    try:
        return {t: conn.execute(f"SELECT rowid AS _row, * FROM {t} ORDER BY rowid").fetchall() for t in SCANNED_TABLES}
    finally:
        conn.close()


def _changed(before, after):
    out = []
    for table in SCANNED_TABLES:
        old = {r["_row"]: r for r in before[table]}
        for row in after[table]:
            was = old.pop(row["_row"], None)
            if was is None:
                out.append(f"{table}: new row {row}")
            elif was != row:
                diff = {k: f"{was[k]!r} -> {row[k]!r}" for k in row if row[k] != was[k]}
                out.append(f"{table} #{row['_row']}: {diff}")
        out += [f"{table}: row #{i} deleted" for i in old]
    return out


@pytest.fixture
def scan(app, outbox):
    """Fetch every link in every email so far the way a scanner would, from a
    fresh client with no cookies, and fail if the database changed."""
    def sweep():
        urls = []
        for mail in outbox.all():
            for path in re.findall(r'href="http://test(/[^"#]*)', mail["html"]):
                if path not in urls:
                    urls.append(path)
        before = _snapshot(app)
        problems = []
        for path in urls:
            scanner = app.test_client()
            for method in ("HEAD", "GET"):
                resp = scanner.open(path, method=method)
                if resp.status_code >= 500:
                    problems.append(f"{method} {path} -> {resp.status_code}")
            # One hop further, as sandbox browsers do: the links on the landing page.
            page = scanner.get(path, follow_redirects=True).get_data(as_text=True)
            for href in set(re.findall(r'href="(/[^"#]*)', page)):
                if not href.startswith("/static/"):
                    scanner.open(href, method="HEAD")
                    scanner.get(href)
            changes = _changed(before, _snapshot(app))
            if changes:
                problems.append(f"scanning {path} changed " + "; ".join(changes))
                before = _snapshot(app)
        assert not problems, "\n".join(problems)
        return len(urls)
    return sweep
