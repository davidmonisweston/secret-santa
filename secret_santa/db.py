"""SQLite storage. One connection per request, rows as dicts."""
import sqlite3

from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    org_name TEXT NOT NULL,
    title TEXT NOT NULL,
    budget TEXT NOT NULL DEFAULT '15',
    currency TEXT NOT NULL DEFAULT '£',
    draw_at TEXT NOT NULL,
    exchange_at TEXT NOT NULL,
    location_name TEXT NOT NULL DEFAULT '',
    location_address TEXT NOT NULL DEFAULT '',
    collection_info TEXT NOT NULL DEFAULT '',
    guidelines TEXT NOT NULL DEFAULT '',
    allowed_domains TEXT NOT NULL DEFAULT '',
    reveal_santas INTEGER NOT NULL DEFAULT 1,
    wipe_after_days INTEGER NOT NULL DEFAULT 0,       -- 0 = keep everything
    wiped_at TEXT,
    signup_token TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'open',          -- open | drawn
    drawn_at TEXT,
    draw_failed_at TEXT,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS event_admins (
    id INTEGER PRIMARY KEY,
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    email TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'editor',          -- owner | editor | viewer
    added_at TEXT NOT NULL,
    UNIQUE(event_id, email)
);

CREATE TABLE IF NOT EXISTS participants (
    id INTEGER PRIMARY KEY,
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    email TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    -- invited: on the provisional list, not answered yet
    -- pending: filled in the sign-up link form, not yet clicked the email
    -- confirmed: in. declined: out, never contacted again. removed: taken out by an admin
    status TEXT NOT NULL,
    source TEXT NOT NULL,                         -- list | link
    likes TEXT NOT NULL DEFAULT '',
    dislikes TEXT NOT NULL DEFAULT '',
    wishlist_url TEXT NOT NULL DEFAULT '',
    sizes TEXT NOT NULL DEFAULT '',
    delivery TEXT NOT NULL DEFAULT 'venue',       -- venue | home
    address TEXT NOT NULL DEFAULT '',
    token TEXT NOT NULL UNIQUE,                   -- sha256 of the personal link token
    token_nonce TEXT,                             -- the link is HMAC(SECRET_KEY, nonce)
    invited_at TEXT,
    confirmed_at TEXT,
    declined_at TEXT,
    bought_at TEXT,
    received_at TEXT,
    joined_after_draw INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE(event_id, email)
);

-- Who buys for whom. Never read by any admin view.
CREATE TABLE IF NOT EXISTS assignments (
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    giver_id INTEGER NOT NULL REFERENCES participants(id),
    recipient_id INTEGER NOT NULL REFERENCES participants(id),
    assigned_at TEXT NOT NULL,
    PRIMARY KEY (event_id, giver_id)
);

CREATE TABLE IF NOT EXISTS exclusions (
    id INTEGER PRIMARY KEY,
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    a_id INTEGER NOT NULL REFERENCES participants(id),
    b_id INTEGER NOT NULL REFERENCES participants(id),
    UNIQUE(event_id, a_id, b_id)
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    giver_id INTEGER NOT NULL,
    recipient_id INTEGER NOT NULL,
    sender TEXT NOT NULL,                         -- giver | recipient
    kind TEXT NOT NULL,                           -- question | answer | thanks
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    reported_at TEXT
);

CREATE TABLE IF NOT EXISTS email_log (
    id INTEGER PRIMARY KEY,
    event_id INTEGER,
    participant_id INTEGER,
    email TEXT NOT NULL,
    kind TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    provider_id TEXT
);
CREATE INDEX IF NOT EXISTS email_log_participant ON email_log(participant_id, kind);

CREATE TABLE IF NOT EXISTS login_tokens (
    token_hash TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT
);

CREATE TABLE IF NOT EXISTS swap_requests (
    id INTEGER PRIMARY KEY,
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    latecomer_id INTEGER NOT NULL REFERENCES participants(id),
    giver_id INTEGER NOT NULL REFERENCES participants(id),
    token TEXT NOT NULL UNIQUE,                   -- sha256 of the emailed token
    status TEXT NOT NULL DEFAULT 'pending',       -- pending | accepted | declined | void
    created_at TEXT NOT NULL,
    resolved_at TEXT
);

CREATE TABLE IF NOT EXISTS rate_hits (
    bucket TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS rate_hits_bucket ON rate_hits(bucket, at);
"""


def connect(path):
    conn = sqlite3.connect(path, detect_types=0, isolation_level=None)
    conn.row_factory = lambda cur, row: {d[0]: v for d, v in zip(cur.description, row)}
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def get_db():
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db(path):
    conn = connect(path)
    conn.executescript(SCHEMA)
    for table, column, decl in MIGRATIONS:
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
    conn.close()


# Columns added after the first release: (table, column, declaration).
MIGRATIONS = [
    ("email_log", "provider_id", "TEXT"),
    ("participants", "token_nonce", "TEXT"),
    ("messages", "reported_at", "TEXT"),
    ("events", "wipe_after_days", "INTEGER NOT NULL DEFAULT 0"),
    ("events", "wiped_at", "TEXT"),
]


def one(sql, *args):
    return get_db().execute(sql, args).fetchone()


def all_(sql, *args):
    return get_db().execute(sql, args).fetchall()


def run(sql, *args):
    return get_db().execute(sql, args)


class transaction:
    """`with transaction():` wraps several writes in BEGIN IMMEDIATE / COMMIT."""

    def __enter__(self):
        get_db().execute("BEGIN IMMEDIATE")

    def __exit__(self, exc_type, *_):
        get_db().execute("ROLLBACK" if exc_type else "COMMIT")
