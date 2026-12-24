"""Fill a fresh dev database with two demo exchanges and print links to look around.

    DATABASE=instance/demo.db .venv/bin/python scripts/seed_demo.py
"""
import os
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MAIL_BACKEND", "outbox")

from secret_santa import create_app, services as s, timeutil  # noqa: E402
from secret_santa.db import run  # noqa: E402

ORGANISER = "organiser@example.com"

PEOPLE = [
    ("Priya Shah", "Hot sauce, houseplants, anything with a frog on it", "Scented candles. Nuts (allergic!)", "venue"),
    ("Tom Okafor", "Board games, good coffee, terrible puns", "Novelty socks, please, I have 40 pairs", "home"),
    ("Hannah Lee", "Knitting, true crime podcasts, oat milk everything", "Chocolate (vegan though, so check)", "venue"),
    ("Marcus Byrne", "Running gear, sourdough, 90s hip hop", "Alcohol", "venue"),
    ("Aisha Rahman", "Stationery. So much stationery. Washi tape", "Bath stuff", "home"),
    ("Ollie Grant", "Lego, spicy crisps, F1", "", "venue"),
    ("Grace Mensah", "Pottery, crosswords, mint anything", "Mugs (I have too many)", "venue"),
    ("Sam Patel", "Cycling, hot chocolate, maps", "Gag gifts", "venue"),
]


def main():
    if "demo" not in os.environ.get("DATABASE", ""):
        sys.exit("Refusing to seed: set DATABASE to a path containing 'demo' (e.g. instance/demo.db).")
    app = create_app()
    with app.test_request_context():
        now = timeutil.now()
        base = {"currency": "£", "location_name": "The office, 3rd floor",
                "location_address": "1 Example Street, London", "guidelines": s.DEFAULT_GUIDELINES,
                "collection_info": "Put wrapped gifts under the tree in reception by noon. Their name on the front, not yours!",
                "allowed_domains": "", "reveal_santas": 1, "wipe_after_days": 0}

        signup = s.create_event({**base, "org_name": "Northpole Logistics", "title": "Northpole Secret Santa 2026",
                                 "budget": "15", "draw_at": timeutil.iso(now + timedelta(days=12, hours=3)),
                                 "exchange_at": timeutil.iso(now + timedelta(days=40))}, ORGANISER)
        emails = [f"{n.split()[0].lower()}@example.org" for n, *_ in PEOPLE]
        s.invite_emails(signup, emails)
        for i, (name, likes, dislikes, delivery) in enumerate(PEOPLE[:5]):
            p = s.one("SELECT * FROM participants WHERE event_id = ? AND email = ?", signup["id"], emails[i])
            s.confirm(signup, p, {"name": name, "likes": likes, "dislikes": dislikes, "wishlist_url": "",
                                  "sizes": "M", "delivery": delivery,
                                  "address": "12 Holly Lane, London N1 2AB" if delivery == "home" else ""})
        p = s.one("SELECT * FROM participants WHERE event_id = ? AND email = ?", signup["id"], emails[5])
        s.decline(signup, p)
        s.signup_via_link(signup, "zoe@example.org", {"name": "Zoe Clarke", "likes": "Cats", "dislikes": "",
                                                       "wishlist_url": "", "sizes": "", "delivery": "venue", "address": ""})

        shop = s.create_event({**base, "org_name": "Elves Inc.", "title": "Elves Inc. Gift Swap",
                               "budget": "20", "draw_at": timeutil.iso(now - timedelta(days=2)),
                               "exchange_at": timeutil.iso(now + timedelta(days=18, hours=5))}, ORGANISER)
        shop_emails = [f"{n.split()[0].lower()}.shop@example.org" for n, *_ in PEOPLE]
        s.invite_emails(shop, shop_emails)
        for i, (name, likes, dislikes, delivery) in enumerate(PEOPLE):
            p = s.one("SELECT * FROM participants WHERE event_id = ? AND email = ?", shop["id"], shop_emails[i])
            s.confirm(shop, p, {"name": name, "likes": likes, "dislikes": dislikes,
                                "wishlist_url": "https://www.amazon.co.uk/hz/wishlist/ls/EXAMPLE" if i % 3 == 0 else "",
                                "sizes": "Medium jumper" if i % 2 else "", "delivery": delivery,
                                "address": "12 Holly Lane, London N1 2AB" if delivery == "home" else ""})
        run("UPDATE events SET draw_at = ? WHERE id = ?", timeutil.iso(now + timedelta(minutes=1)), shop["id"])
        s.run_draw(s.event_by_id(shop["id"]))
        run("UPDATE events SET draw_at = ? WHERE id = ?", timeutil.iso(now - timedelta(days=2)), shop["id"])
        shop = s.event_by_id(shop["id"])
        people = s.participants(shop["id"], "confirmed")
        for p in people[:3]:
            s.mark_bought(p)
        asker = people[4]
        s.post_message(shop, asker, s.recipient_of(asker), "giver", "question", "Dark or milk chocolate?")
        late = s.signup_via_link(shop, "nina@example.org", {"name": "Nina Volkova", "likes": "Jigsaws, tea",
                                                             "dislikes": "", "wishlist_url": "", "sizes": "",
                                                             "delivery": "venue", "address": ""})
        s.confirm(shop, s.participant(late["id"]))

        token = s.new_token()
        run("INSERT INTO login_tokens (token_hash, email, created_at, expires_at) VALUES (?,?,?,?)",
            s._hash(token), ORGANISER, timeutil.now_iso(), timeutil.iso(now + timedelta(days=1)))
        base_url = app.config["BASE_URL"]
        print(f"Organiser sign-in: {base_url}/admin/login/{token}")
        print(f"Sign-up link:      {base_url}/join/{signup['signup_token']}")
        invited = s.one("SELECT * FROM participants WHERE event_id = ? AND email = ?", signup["id"], emails[6])
        print(f"Invited (no answer yet): {base_url}/p/{s.ptoken(invited)}")
        confirmed = s.one("SELECT * FROM participants WHERE event_id = ? AND email = ?", signup["id"], emails[0])
        print(f"In, waiting for draw:    {base_url}/p/{s.ptoken(confirmed)}")
        print(f"Shopping (not bought):   {base_url}/p/{s.ptoken(people[4])}")
        print(f"Shopping (bought):       {base_url}/p/{s.ptoken(people[0])}")
        recip = s.recipient_of(asker)
        print(f"Has a question waiting:  {base_url}/p/{s.ptoken(recip)}")
        print(f"Latecomer:               {base_url}/p/{s.ptoken(late)}")


if __name__ == "__main__":
    main()
