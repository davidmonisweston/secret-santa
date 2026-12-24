# Secret Santa

**A festive, passwordless Secret Santa for workplaces, where even the organiser cannot peek.**

Share one link. People fill in a gift tag, names are drawn on the day, and everyone gets a present to
unwrap with their person inside. The app handles the reminders, the questions, the dropouts and the
latecomers.

![The home page: "Secret Santa, sorted." beside a stack of presents](docs/images/home.png)

## Why another one?

Most Secret Santa tools want an account or show adverts. Many let the organiser see every pair, and
when somebody drops out they often redraw the whole group. This one takes a different line:

- **Organisers are kept in the dark:** no admin page, export or log shows a pairing. The
  [security review](docs/security-review.md) records what could still be inferred.
- **Nobody needs a password:** organisers sign in with a single-use emailed link. Everyone else has a
  personal link.
- **Late changes stay small:** a latecomer or a leaver normally changes one existing pairing, not
  everybody's.
- **Saying no is easy:** one button to bow out, and the emails stop.

## How it works

| | |
|:---:|:---:|
| ![A wrapped present with the label "Tap to unwrap"](docs/images/wrapped.png) | ![An unwrapped gift tag showing the recipient's name, likes and dislikes](docs/images/unwrapped.png) |
| Names are drawn. Tap to unwrap... | ...and meet your person. |

1. **Set up.** An organiser picks the budget, the dates and the place, then shares a link or pastes in
   a list of emails. "Never match" rules keep couples and housemates apart.
2. **Join.** People fill in a tag: likes, hard nos, sizes, a wishlist, and delivery to the office or
   home. Only their Santa sees it.
3. **Draw.** Names are drawn automatically as one big loop, so everyone gives once, receives once, and
   no two people simply swap.
4. **Shop.** Santas can ask their person anonymous questions. Gentle (relentless) reminders stop when
   they press "I've bought it".
5. **Celebrate.** Afterwards people can say an anonymous thank you and, if the organiser allows it,
   find out who their Santa was. Personal details can then be wiped automatically.

![The organiser's page: sign-up totals, a countdown to the draw and the list of people](docs/images/organiser.png)

## Under the bonnet

The app is deliberately small: Flask, SQLite and Jinja, with plain CSS and JavaScript. There is no
build step, and there are three Python dependencies. The care went into the parts that are easy to get
wrong.

**The draw is a graph problem.** The app looks for a single cycle through everybody that respects every
"never match" rule. A shuffle nearly always finds one. When the rules are tight, it falls back to a
randomised depth-first search with a time limit. Latecomers are spliced into the loop and leavers are
spliced out, with the rules rechecked each time. See [`draw.py`](secret_santa/draw.py).

**Email scanners cannot press buttons.** Corporate mail filters open every link before a person does. In
the first live run, a scanner's `HEAD` requests opted three people out. Now no emailed link changes
anything without a button press, and a test plays the scanner: it fetches every link in every email,
follows the links it finds there, and fails if one database row has changed.

**Emails survive a bad day.** The draw commits first and the emails follow. Retries carry an idempotency
key, one bad address does not hold up the rest, and a scheduled job every 15 minutes picks up anything
missed. If something is still stuck, the app emails its owner, and a health check lets an outside
monitor notice when the app cannot.

**A copy of the database does not unlock anyone's page.** Personal links are derived from a secret key,
and only their hashes are stored. Forms have CSRF protection, sign-ups are rate limited, and a strict
content security policy is set.

### Tested by causing muddles

Most of the 104 tests go through the app's real routes. The most useful one plays out 40 random stories of invitations,
opt-outs, rules, draws, latecomers, swaps, purchases and removals. After every one of up to 35 steps, it
checks that the draw is still one unbroken loop, that the rules hold wherever they possibly can, and that
everyone has been told who they are buying for.

## How it was built

I built this with [Claude Code](https://claude.com/claude-code). I set the brief, made the product and design
decisions, and chose which review findings to fix and which risks to accept. Claude wrote most of the code
and tests. A separate Claude agent, which had not written the code, reviewed it for security and failure
modes.

It then ran a real workplace exchange, and real use found things that review had not:

| Date (2026) | What happened, and what changed |
|---|---|
| 19 October | Built from a written brief and [market research](docs/market-research.md), then tested with real email. The first [review](docs/security-review.md) raised 16 findings, including two ways to infer a pairing and a data leak between exchanges. |
| 26 October | A mail scanner opted people out. Fixed the same day, and the scanner became a permanent test. Further reviews looked at timing, races, insiders and outages. The random-story test, added then, found that removing somebody could break a "never match" rule. |
| 3 November | A password manager filled in a personal address, so a sign-in link silently went nowhere. Email boxes now steer towards the work address. |
| 11 November | Some people opened their invitation and left, thinking that they had joined. The wording now says "You are not in yet". |
| 17 November | A small wording fix just after a draw emailed everybody. The app now shows what changed and asks first. |
| 18 November | When a latecomer swap went through, the other people asked heard nothing. Now they do. |

[Decisions](docs/decisions.md) records the reasoning, including the ideas left for next year.

## Try it

Tested on Python 3.14.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest
.venv/bin/python -m pytest -q

# Fill a demo database with fictional people, and print links to look around
export DATABASE=$PWD/instance/demo.db BASE_URL=http://localhost:5050 CREATOR_EMAILS=organiser@example.com DEV_TOOLS=1
.venv/bin/python scripts/seed_demo.py
.venv/bin/flask --app secret_santa run --port 5050
```

No real email is sent. Messages are written to `instance/outbox/`, and you can read them at
`http://localhost:5050/dev/outbox`.

## Configuration

Set these in the environment or in a `.env` file.

| Variable | Meaning |
|---|---|
| `SECRET_KEY` | Signs sessions and derives every personal link. **Changing it breaks every link already sent.** |
| `DATABASE` | Path to the SQLite file |
| `BASE_URL` | Used to build the links in emails |
| `MAIL_BACKEND` | `outbox` (the default, writes to disk) or `resend` (sends real email) |
| `MAIL_FROM` | For example, `Secret Santa <santa@example.com>` |
| `RESEND_API_KEY` | A [Resend](https://resend.com) key with sending access |
| `CREATOR_EMAILS`, `CREATOR_DOMAINS` | Who may start an exchange, separated by commas |
| `MAIL_COPY_OUTBOX` | `1` also keeps a local copy of real emails |
| `DEV_TOOLS` | `1` turns on `/dev/outbox`, for local use only |

To host it, see [running it in production](docs/operations.md).

## Read more

| Document | What is in it |
|---|---|
| [Decisions](docs/decisions.md) | The brief, and each product, design and technical choice with its reason |
| [Design](docs/design.md) | The gift tag idea, colours, type and signature details |
| [Security review](docs/security-review.md) | Each finding, what was fixed and what was accepted |
| [Market research](docs/market-research.md) | How existing tools work, and workplace good practice |
| [Operations](docs/operations.md) | Hosting, deploying, monitoring and backups |

## Licence

[MIT](LICENSE). Created by David Monis-Weston.
