# Decisions log

What was decided while building the app, and why. Dates are 2026.

## The brief

A tool to run Secret Santa at work. Requirements:

- **Setup.** Admins set the org name, draw date, exchange/celebration date and location, with
  gift-collection info. Several admins can watch or edit. They see who was invited, who confirmed
  and who bought, but **never who is paired with whom**.
- **Sign-up.** A shareable sign-up link, plus a pasted list of provisional emails. Provisional
  people are reminded until the draw date to say in or out. "Out" means never contacted again.
- **Details.** Name, email, gift info, and delivery: to the office/venue, or to home with an address
  that only their Santa sees.
- **Draw and shopping.** On the draw date, random allocation. Everyone gets their person's details,
  and the site nags them to buy until they click "bought".
- **Latecomers (nice to have).** An admin asks someone who hasn't bought yet to swap. That person then
  buys for the latecomer, who takes over their old recipient.
- **Feel.** Slick. No usernames or passwords, at most an emailed link. Super festive and fun.
- **Hosting.** A single small server behind Cloudflare.

## Product decisions

| Decision | Choice | Why |
|---|---|---|
| Email provider | Resend (transactional) | Mail sent straight from a small server lands in spam. |
| Scope | Many exchanges per site | Next year, or another team, works with no code changes. |
| Who can create exchanges | Allowlisted emails only (`CREATOR_EMAILS`) | Stops strangers using the sending allowance. |
| Never-match pairs | Admin-set, symmetric | For couples, housemates and so on. |
| Reminder cadence | Escalating. Invites: weekly, then 3 days and 1 day before the draw. Buying: 21, 14, 7, 3 and 1 days before the swap | Recommended during design, and accepted. |
| Gift info | Likes, dislikes/allergies, wishlist link, sizes | All four were wanted from the start. |
| Budget | Per exchange, with a currency symbol; £15 suggested | Shown everywhere a gift is mentioned. |
| Data retention | Owners get a manual "Wipe details" button and an optional auto-wipe N days after the party (0 = never). | First built to keep everything unless asked. New exchanges now start at 30 days. |
| Extras from the market research | Anonymous Q&A, reveal plus thank-you, festive countdown, editable house-rules card | All four chosen. |
| Theme | Christmas only, with no neutral "winter swap" mode | Inclusivity is handled by opt-in and easy decline instead. |
| Draw shape | One single loop | No two-person swaps, and everyone gives and receives exactly once. |
| Latecomers | A swap-in, with no full re-draw | The market tools re-draw everyone; this changes one pairing. |
| Latecomer swaps: asking, not reassigning | Organisers ask one or more people who haven't bought yet; the first yes wins. Then everyone else asked gets "All sorted, thank you" (keep your original person) and organisers get "[latecomer] is in the draw". Neither email says who swapped. | Someone who hasn't clicked "bought" may still have started, so nobody moves without agreeing. Before the two emails existed, the others heard nothing and organisers only saw the latecomer drop off the list. |
| Leavers after the draw | Their Santa takes over their recipient | Only one other assignment changes. |
| Organisers taking part | In the draw by default; anyone can opt themselves out on the Organisers tab | Requested after the review. |
| Who edits what | Participants edit their own tag at any time before the party, and their Santa is told. Organisers can fix only name and email. | Organisers must never see addresses. |

## Design decisions

- **Direction.** Taste-skill dealt "The page is the object". The object chosen was the **gift tag**:
  notched tags, a present you unwrap, and stationery-style cards.
- **Not too Victorian.** Archival imagery was dropped and replaced with a modern,
  tongue-in-cheek, flat Christmas palette and art drawn in code.
- **House rules overridden.** Emoji, gradients, glows, shadows and decorative shapes are allowed.
  These are all banned by taste-skill's house rules, which otherwise apply.
- **Organiser page in tabs** (People, Invite & share, Draw & rules, Organisers, Settings). A
  long right-hand column proved hard to use. Latecomers sit at the top of People.
- **Placeholders are generic and fictional** ("Northpole Logistics Ltd", `example.com`).

## Technical decisions

- **Stack.** Flask + SQLite + Jinja, plain CSS/JS with no build step. Gunicorn behind a
  reverse proxy.
- **Passwordless.** Organisers sign in by a single-use, 30-minute emailed link. Participants use a
  personal link.
- **Every email link needs a button press before it changes anything.** This covers sign-in, opting
  in or out, confirming a sign-up and marking bought. Corporate mail scanners (Microsoft
  Defender/Safe Links) open links automatically.
- **Email boxes steer autofill to the work address.** They use `autocomplete="work email"`, keep
  `type="email"` for the phone keyboard, and tell LastPass, 1Password and Bitwarden to keep out. A
  `known_email` cookie (400 days, set when someone signs in or opens their personal link, cleared on
  sign-out) prefills the box. Added after a password manager filled in a personal address and the
  sign-in link went nowhere, silently.
- **Links are stored hashed.** A personal link is `HMAC(SECRET_KEY, nonce)`; the database holds the
  nonce and a SHA-256 of the link. A copy of the database alone opens nobody's page. Rotating
  `SECRET_KEY` breaks every emailed link.
- **Email is decoupled from the draw.** The draw commits, then emails go out (with retries), and the
  15-minute tick re-sends anything missed.
- **Organisers are asked before a change of plan is emailed out.** After the draw, a save that
  changes the swap date, place, address, budget or drop-off note shows what changed and saves
  nothing until the organiser picks "Save without emailing" (first, so Enter is safe) or "Save and
  email everyone". Added after a small wording fix, saved
  seconds after a draw, emailed everybody.
- **Admins can't see pairings, by construction.** No admin page, export or log shows who has whom.
  The review looked for ways to infer it, and what remains is listed in `security-review.md`.

## Ideas for next year

- **Show organisers who has unwrapped their person.** Add an "Unwrapped" pill and filter on the
  People tab, like "Bought". Record the moment someone taps "Tap to unwrap" on their page (a quiet
  POST from the page's script), not the page visit: Microsoft 365 Safe Links opens every emailed link
  to scan it, so visits would show everyone as opened. Show only whether, never whom.
  "Not unwrapped" means "has not opened their page", since the name can be read in the email preview.
