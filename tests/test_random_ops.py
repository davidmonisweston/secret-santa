"""Random sequences of what people and organisers do, checked after every step.

Each seed plays out a different muddle of invites, opt-ins, opt-outs,
exclusions, the draw, latecomers, swaps, purchases and removals, through the
real routes. After every step the draw must still be one loop of confirmed
people that respects the exclusions, everyone in it must have been told who
they're buying for, and nobody's page may error.
"""
import random
import re

import pytest

from secret_santa import services as s
from secret_santa.db import connect
from secret_santa.draw import splice_out_keeping_rules

from test_flow import details, make_event


def is_single_loop(loop):
    if not loop:
        return True
    start = next(iter(loop))
    seen, cur = set(), start
    while cur not in seen:
        seen.add(cur)
        cur = loop[cur]
    return cur == start and seen == set(loop) and set(loop.values()) == set(loop)


class World:
    def __init__(self, app, client, form, outbox, slug, rng):
        self.app, self.client, self.form, self.outbox, self.slug, self.rng = app, client, form, outbox, slug, rng
        self.pages = {}  # email -> personal link
        self.n = 0
        self.log = []
        self.unkeepable = set()  # never-match rules no removal could have kept

    def q(self, sql, *args):
        conn = connect(self.app.config["DATABASE"])
        try:
            return conn.execute(sql, args).fetchall()
        finally:
            conn.close()

    def people(self, *statuses):
        rows = self.q("SELECT * FROM participants WHERE email != 'boss@example.org'")
        return [r for r in rows if not statuses or r["status"] in statuses]

    def event(self):
        return self.q("SELECT * FROM events WHERE slug = ?", self.slug)[0]

    def loop(self):
        return {r["giver_id"]: r["recipient_id"] for r in self.q("SELECT * FROM assignments")}

    # ---------------------------------------------------------------- actions

    def invite(self):
        self.n += 1
        email = f"p{self.n}@x.org"
        self.form(f"/admin/e/{self.slug}/invite", {"emails": email, "send_now": "1"})
        self.pages[email] = self.outbox.link(email)
        return email

    def opt_in(self):
        who = self.people("invited", "declined")
        if who:
            p = self.rng.choice(who)
            self.form(self.pages[p["email"]] + "/in", details(f"Person {p['id']}"))
            return p["email"]

    def opt_out(self):
        who = self.people("invited", "confirmed")
        if who:
            p = self.rng.choice(who)
            self.form(self.pages[p["email"]] + "/out")
            return p["email"]

    def exclude(self):
        who = self.people("invited", "confirmed")
        if len(who) >= 2:
            a, b = self.rng.sample(who, 2)
            self.form(f"/admin/e/{self.slug}/exclusions", {"a": a["id"], "b": b["id"]})
            return f"{a['email']} x {b['email']}"

    def draw(self):
        if self.event()["status"] == "open":
            self.form(f"/admin/e/{self.slug}/draw")
            return "draw"

    def bought(self):
        loop = self.loop()
        if loop:
            pid = self.rng.choice(sorted(loop))
            email = self.q("SELECT email FROM participants WHERE id = ?", pid)[0]["email"]
            self.form(self.pages[email] + "/bought")
            return email

    def remove(self):
        who = self.people("invited", "confirmed", "declined")
        if who:
            p = self.rng.choice(who)
            loop = self.loop()
            if p["id"] in loop and len(loop) > 3:
                rules = [(r["a_id"], r["b_id"]) for r in self.q("SELECT a_id, b_id FROM exclusions")]
                bought = {r["id"] for r in self.q("SELECT id FROM participants WHERE bought_at IS NOT NULL")}
                if splice_out_keeping_rules(loop, p["id"], rules, bought) is None:
                    self.unkeepable.update(rules)
            self.form(f"/admin/e/{self.slug}/p/{p['id']}/remove")
            return p["email"]

    def ask_swap(self):
        with self.app.app_context():
            event = s.event_by_slug(self.slug)
            late = s.latecomers(event["id"])
            if not late:
                return None
            latecomer = self.rng.choice(late)
            options = s.swap_candidate_people(event, latecomer)
        if options:
            giver = self.rng.choice(options)
            self.form(f"/admin/e/{self.slug}/latecomer/{latecomer['id']}/ask/{giver['id']}")
            return f"{giver['email']} for {latecomer['email']}"

    def answer_swap(self):
        mails = [m for m in self.outbox.all() if "favour" in m["subject"]]
        if mails:
            mail = self.rng.choice(mails)
            path = re.search(r"http://test(/swap/[\w-]+)", mail["html"]).group(1)
            self.form(path, {"answer": self.rng.choice(["yes", "no"])})
            return path

    # ---------------------------------------------------------------- invariants

    def check(self):
        loop = self.loop()
        status = {r["id"]: r for r in self.q("SELECT * FROM participants")}
        where = " / ".join(self.log[-6:])
        assert is_single_loop(loop), f"not one loop after {where}: {loop}"
        assert all(g != r for g, r in loop.items()), f"someone buys for themselves after {where}"
        bad = [status[g]["email"] + ":" + status[g]["status"] for g in loop if status[g]["status"] != "confirmed"]
        assert not bad, f"not-confirmed people in the draw after {where}: {bad}"
        for row in self.q("SELECT a_id, b_id FROM exclusions"):
            a, b = row["a_id"], row["b_id"]
            if (a, b) in self.unkeepable:
                continue
            assert loop.get(a) != b and loop.get(b) != a, f"exclusion {a}/{b} broken after {where}"
        for g, r in loop.items():
            assigned = self.q("SELECT assigned_at FROM assignments WHERE giver_id = ?", g)[0]["assigned_at"]
            told = self.q("SELECT 1 FROM email_log WHERE participant_id = ? AND kind = 'assignment' "
                          "AND sent_at >= ?", g, assigned)
            assert told, f"{status[g]['email']} never told about their giftee after {where}"
        for email, page in self.pages.items():
            code = self.client.get(page).status_code
            assert code < 500, f"{email}'s page -> {code} after {where}"


ACTIONS = ["invite", "invite", "opt_in", "opt_in", "opt_in", "opt_out", "exclude", "draw",
           "bought", "remove", "ask_swap", "answer_swap", "answer_swap"]


@pytest.mark.parametrize("seed", range(40))
def test_random_muddles_keep_the_draw_sound(app, client, form, outbox, seed):
    rng = random.Random(seed)
    slug = make_event(client, form, outbox)
    world = World(app, client, form, outbox, slug, rng)
    for _ in range(4):
        world.invite()
    for _ in range(35):
        action = rng.choice(ACTIONS)
        did = getattr(world, action)()
        world.log.append(f"{action}({did})")
        world.check()
