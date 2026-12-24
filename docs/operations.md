# Running it in production

How to host, deploy, monitor and repair the app. Hostnames here are examples.

## Layout on the server

| Thing | Where |
|---|---|
| Code | `/var/www/secret-santa` (rsynced from a checkout; no git on the server) |
| Settings | `/var/www/secret-santa/.env`, mode 600. See the configuration table in the [README](../README.md#configuration) |
| Database | `/var/www/secret-santa/instance/santa.db` (SQLite, WAL) |
| App | `secret-santa.service`: gunicorn, two workers, on `127.0.0.1:5010` |
| Scheduler | `secret-santa-tick.timer`: runs `flask --app secret_santa tick` every 15 minutes |
| Backups | `secret-santa-backup.timer`: nightly at 03:30 to `instance/backups/`, 14 days kept, on the same disk |
| Web server | Any reverse proxy. An Apache example is in `deploy/apache-vhost.example.conf` |

The tick takes a lock, so a hand-run tick cannot double up with the timer. Reminders go out only
between 08:00 and 20:00 UK time. The draw and the assignment emails go whenever they are due.

## First set-up

1. Create `/var/www/secret-santa/.env` with `SECRET_KEY`, `BASE_URL`, `MAIL_BACKEND=resend`,
   `MAIL_FROM`, `RESEND_API_KEY` and `CREATOR_EMAILS`.
2. Copy the units in `deploy/` to `/etc/systemd/system/`, and adapt the Apache example.
3. Copy `deploy/deploy.env.example` to `deploy/deploy.env` and fill in the host, key and URL.
4. Run `./deploy/deploy.sh`, then enable the service and both timers.

## Deploying

```bash
.venv/bin/python -m pytest -q      # all green first
./deploy/deploy.sh                 # rsync, pip install, restart, then check the live site
```

The script never touches `.env` or `instance/`. It finishes by fetching the live site and importing
the app, so a broken deploy fails loudly.

Schema changes go in `db.py` twice: in `SCHEMA` for new databases, and in `MIGRATIONS` for existing
ones. Migrations run when the app starts.

## Email

Mail goes through [Resend](https://resend.com). Verify a dedicated subdomain there, and use an API
key with sending access to that domain only.

| Type | Name | Purpose |
|---|---|---|
| TXT | `resend._domainkey.secretsanta` | DKIM public key, from Resend |
| MX and TXT | `send.secretsanta` | Bounce handling and SPF, from Resend |
| TXT | `_dmarc.secretsanta` | DMARC policy. Start at `p=none`, and tighten once real emails show `dmarc=pass` |

`scripts/mail_status.py` asks Resend what happened to each logged email. It needs a full-access key,
so run it from your own machine, not the server.

### Corporate mail filters

- **Scanners open links.** Services such as Microsoft Safe Links fetch every link, with HEAD as well
  as GET. Flask answers HEAD with the GET view, so a route's "just show the page" branch must be
  `request.method != "POST"`, never `== "GET"`.
- **Scanning takes time.** An email can sit in a filter for a minute or more before it arrives.
- **Check the log before blaming the filter.** "Check your inbox" shows for any address, so a
  mistyped address looks just like a slow email. If `email_log` has no row, nothing was sent.
- **If mail lands in Junk,** check the headers for `dmarc=pass`, and ask the organisation's IT team to
  allowlist the sender.

## When something breaks

- **Alarm emails.** The tick emails everyone in `CREATOR_EMAILS`, at most every six hours, when a tick
  fails, when assignment emails are still unsent after an hour, or when a draw is over an hour late.
- **Health check.** `/healthz` answers 200 when the site is up, the database answers and the tick
  finished cleanly within 40 minutes. Otherwise it answers 503. Point an uptime monitor on another
  machine at it: that still works when the server, the tick or the mail provider is down.
- **Logs.** `journalctl -u secret-santa` and `journalctl -u secret-santa-tick`.

## Common jobs

**Restore a backup.** Stop the service and the tick timer. Copy `instance/backups/santa-YYYYMMDD.db`
over `instance/santa.db`, delete any `santa.db-wal` and `santa.db-shm`, then start both again. Keep the
same `SECRET_KEY`, or every personal link breaks.

**Let someone else create exchanges.** Add their address to `CREATOR_EMAILS`, then restart the service.

**Run the tick by hand.** `sudo systemctl start secret-santa-tick.service`. The email log stops
anything going twice.

Do not `source` the `.env` in a shell: the `<>` in `MAIL_FROM` breaks it. The app loads it itself.

## Testing with real email

Run a local server with `MAIL_BACKEND=resend MAIL_COPY_OUTBOX=1` and invite plus-addressed aliases of
your own mailbox. Links point at `BASE_URL`. Delete the local database afterwards, because it holds
real pairings and addresses.
