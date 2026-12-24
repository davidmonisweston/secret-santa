# Security and functionality review (October 2026)

A read-only review by a separate AI agent (Claude Fable), run on the day the first version was built. Its findings were
spot-checked against the code. Regression tests are in `tests/test_fixes.py`. This was not a
professional penetration test.

| # | Severity | Finding | Status |
|---|---|---|---|
| 1 | Critical | **The organiser could infer pairings from post-draw never-match rules plus the latecomer swap list.** Adding then removing a rule for a latecomer made the swap list drop the person and their Santa. | **Fixed later.** The route now refuses rule changes once names are drawn. |
| 2 | High | **The organiser could infer pairings from the "their Santa has already bought" warning** on the remove page, by watching which warning flips when the bought count rises. | **Accepted.** The warning says yes or no, never who, but a determined organiser could work it out. |
| 3 | High | **Cross-exchange data leak.** Never-match rules accepted any participant id, so an editor could list other exchanges' names and emails. | **Fixed.** `participant_in_event()` checks every id from a form; the rules list also joins on event. |
| 4 | High | **The sign-up link could send unlimited emails to any address**, each followed by reminders. | **Fixed.** See "Sign-up abuse protections" below. |
| 5 | Medium | **A plain GET of a confirmation link confirmed the sign-up**, so mail scanners could confirm one someone else had made in your name. | **Fixed.** The link opens an "Is this you?" page; confirming takes a POST. |
| 6 | Medium | **Re-adding a removed person crashed with a 500 (foreign key)** if they had been in a swap request. | **Fixed.** The existing row is reset with a new link instead of being deleted. |
| 7 | Medium | **An owner could demote themselves**, leaving the exchange with no owner. There was no way to hand over. | **Fixed.** The owner's role can't change via "add"; a "Make owner" handover was added. |
| 8 | Medium | **Draw-day emails were sent inside the request with no retry**, so a timeout or blip left people unemailed. | **Fixed.** The draw commits first, emails go out after it with three tries, and the tick re-sends any assignment without a matching email. |
| 9 | Medium | **A last-minute link sign-up who clicked after the draw was told "you're out".** | **Fixed.** Pending sign-ups survive the draw and become latecomers when they confirm. |
| 10 | Medium | **No backups, plaintext links in the database, and a copy of live data on a laptop.** | **Mostly fixed.** Links are hashed, local copies are deleted, and there is a nightly backup. It sits on the same disk. |
| 11 | Low | **Concurrency windows.** Swap/remove read the loop outside the transaction; "Draw now" racing the tick sent a false "draw failed" email; a double-click sent two swap emails. | **Fixed.** Loop reads moved inside `BEGIN IMMEDIATE`; the already-drawn case is ignored; duplicate requests are refused. |
| 12 | Low | **Removal and swaps reveal one defunct or known pairing** to the organiser. | **Accepted.** This is inherent to the feature. |
| 13 | Low | **Session and token hygiene.** 30-day sessions; login tokens never pruned; timing showed which addresses belong to organisers; links in access logs. | **Fixed:** 7-day sessions; tokens and rate-limit hits are pruned in the tick; login email sent in the background so response time doesn't vary. Links still appear in web server and proxy logs (accepted). |
| 14 | Low | **`/dev/outbox` was unauthenticated and had an XSS** in its index. | **Fixed.** It's escaped, and refused unless `MAIL_BACKEND=outbox`, `DEV_TOOLS=1` and the site isn't https. |
| 15 | Low | **A pending row clicked after the party** emailed organisers about a "latecomer". | **Fixed.** It's declined instead. |
| 16 | Nit | `next=` was ignored at login; a POST to an unknown path gave 400; no HSTS; `seed_demo.py` could seed any database. | **Fixed.** `next` is honoured for `/admin/` paths only; unknown POSTs give 404; HSTS is on; the seed script refuses unless the path contains "demo". |

## Sign-up abuse protections (finding 4)

- **Rate limits** on sign-ups, per IP from `CF-Connecting-IP`:

  | Where | Limit |
  |---|---|
  | `/join` per IP | 60 an hour, because a whole office can share one IP |
  | `/join` per address | 5 an hour |
  | `/join` per exchange | 120 an hour |
  | `/lost` per IP | 30 an hour |
  | Organiser login per IP | 30 an hour |
  | Messages per participant | 20 a day, of which 5 can be questions |

- **Honeypot.** A hidden `website` field; bots that fill it get a fake success and no email.
- **No repeat emails.** At most one confirm or "your link" email per address per 10 minutes.
- **Pending cap.** At most 60 unconfirmed sign-ups per exchange; after that, the link asks people to
  get an invite.
- **One reminder only** for unconfirmed link sign-ups, since the address may not be theirs.
- **Invites can't be blocked by a sign-up.** An attacker can't block a real colleague by registering
  their address first. At first an organiser's invite wiped the pending row and started again. Now
  it keeps the tag and sends the "you're not quite in yet" reminder, so genuine sign-ups don't lose
  what they typed. The colleague still gets in: the confirmation page shows what was typed ("Is this
  you?") and they can lock in and then change it. Only an organiser can trigger this reminder, as with
  the Nudge button.

## Suggested improvements (all shipped)

- Participants can edit their tag after the draw, and their Santa gets a "tag updated" email.
- Organisers can fix a participant's name or email (not their private details), resend their link,
  view their email history, remove several people at once, and download a CSV (no addresses or likes).
- Ready-made Slack/Teams invite text with a copy button.
- "Report" on anonymous messages. Organisers get the text, never the sender.
- Optional auto-wipe of personal details N days after the swap.
- Ownership transfer; organisers take part by default.

## Still open

- **Off-server backups.** The nightly copy sits on the same disk as the database.
- **The "Santa has already bought" warning** (finding 2). Dropping it would close the inference, at the
  cost of a useful prompt before removing someone.
- **A prank tag is shown to the real person.** Re-inviting an unconfirmed sign-up keeps what was typed
  and the original link, so genuine sign-ups lose nothing. The options for tightening this are a fresh
  link with each reminder, or a "Not me, start again" button on the confirmation page.
