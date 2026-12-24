# Design notes

## Direction

- **Process.** Built with the frontend-design skill and the taste-skill repo (Leonxlnx/taste-skill).
  Taste-skill dealt the direction **"The page is the object"** (seed 409589595). The object chosen
  was the **gift tag**:
  - Pages are notched tags with a punched hole.
  - The assignment is a wrapped present you tap to unwrap, with confetti; the giftee's tag rises out.
  - Sign-up is "To: whoever ends up with you".
- **Modern, not Victorian.** The brief was "modern festive, lots of fun, tongue in cheek", so
  archival imagery was dropped.
- **Copy.** Cheeky but always clear: "Gentle (relentless) reminders", "bah humbug" for opt-outs (shown
  to organisers only), "Whoa there, Rudolph" for rate limits.

## Tokens

| Role | Value |
|---|---|
| Pine (ground) | `#0b3d2e` |
| Pine deep (panels) | `#062619` |
| Pine lit | `#13573f` |
| Candy red (action) | `#ff3b4e` / deep `#d81f35` |
| Tinsel gold (accent, countdown) | `#ffc83d` |
| Mint (success) | `#b9f3dc` |
| Snow (paper) | `#ffffff` / frost `#eef8f4` |
| Ink | `#0a2a1f` |

Type is **Bricolage Grotesque** 800 for display and **Figtree** for text, both from Google Fonts.

## Signature elements

- Twinkling fairy-light strand across the top of every page (SVG, CSS animation).
- Canvas snowfall, paused when the tab is hidden.
- Candy-cane stripe, sticker badges, and a stack of presents drawn in SVG on the home page.
- Countdown boxes to the draw or the swap.
- Chunky pill buttons with a pressed-down shadow.
- **Reduced motion:** with `prefers-reduced-motion`, all animation and snow are off.

## Taste-skill rules deliberately overridden 

- **Allowed:** emoji, gradients, glows, shadows on resting elements, decorative shapes. There are no
  photographs; all art is drawn in code.
- **Expected inspector FAILs:** emoji, gradient, shadow, few-pictures and font-not-dealt are expected
  and defended. Its "numbering" FAIL is the countdown.
- **Still followed:** headlines kept to two lines with `text-wrap: balance`, equal margins, a heading
  on every section, one primary action per screen, body text at 16px or more, and checks at 390, 768
  and 1440px.

## Organiser screen

- **Layout.** A header and stat tiles, then a pill tab bar: People (with a red "N late" badge),
  Invite & share, Draw & rules, Organisers, Settings. Each tab uses the full width, mostly as two
  columns.
- **URLs.** The hash picks the tab, so redirects to `#people`, `#rules` or `#organisers` land
  correctly. The last tab is remembered per exchange.
- **Without JavaScript,** all panels show stacked.

## Emails

- **Layout.** Table-based with inline styles, a pine background, a white card and a candy-stripe band.
  Outlook ignores CSS gradients, so the stripe shows solid red there; that's fine.
- **Assignment emails never contain the recipient's name.** "Screens are nosy": the reveal happens
  on the page.
