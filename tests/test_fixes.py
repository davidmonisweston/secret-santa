"""Regression tests for the review fixes and the organiser improvements."""
import re
import sqlite3
from datetime import datetime, timezone

from secret_santa import mail, timeutil
from secret_santa.reminders import tick

from test_flow import details, make_event, sign_in


def link_signup(form, outbox, slug_page, email, name):
    signup = re.search(r'value="http://test(/join/[\w-]+)"', slug_page).group(1)
    form(signup, {"email": email, **details(name)})
    return signup


def event_page(client, slug):
    return client.get(f"/admin/e/{slug}").get_data(as_text=True)


def three_in_and_drawn(client, form, outbox, slug, names=("Ann", "Bob", "Cat", "Dan")):
    emails = [f"{n.lower()}@x.org" for n in names]
    form(f"/admin/e/{slug}/invite", {"emails": " ".join(emails), "send_now": "1"})
    pages = {}
    for e, n in zip(emails, names):
        pages[e] = outbox.link(e)
        form(pages[e] + "/in", details(n))
    form(f"/admin/e/{slug}/draw")
    return pages


def giftee(client, page):
    return re.search(r'id="giftee">([^<]+)<', client.get(page).get_data(as_text=True)).group(1)


def db(app):
    return sqlite3.connect(app.config["DATABASE"])


def test_exclusions_cannot_reach_other_events(app, client, form, outbox):
    slug1 = make_event(client, form, outbox, title="One")
    form(f"/admin/e/{slug1}/invite", {"emails": "a@x.org", "send_now": "1"})
    slug2 = make_event(client, form, outbox, org_name="Other", title="Two")
    form(f"/admin/e/{slug2}/invite", {"emails": "Secret Person <secret@y.org>", "send_now": "1"})
    ids = dict(db(app).execute("SELECT email, id FROM participants").fetchall())
    form(f"/admin/e/{slug1}/exclusions", {"a": ids["a@x.org"], "b": ids["secret@y.org"]})
    page = event_page(client, slug1)
    assert "Secret Person" not in page and "secret@y.org" not in page
    assert db(app).execute("SELECT count(*) FROM exclusions").fetchone()[0] == 0


def test_signup_link_resists_spam(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    page = event_page(client, slug)
    signup = re.search(r'value="http://test(/join/[\w-]+)"', page).group(1)
    # The same address over and over gets one email, not many
    for _ in range(4):
        form(signup, {"email": "victim@x.org", **details("V")})
    assert len(outbox.to("victim@x.org")) == 1
    # Bots that fill the hidden field get nothing sent
    form(signup, {"email": "bot@x.org", "website": "spam", **details("B")})
    assert outbox.to("bot@x.org") == []
    # A whole office behind one IP can sign up, but one machine firing sign-ups is cut off
    statuses = [form(signup, {"email": f"r{i}@x.org", **details("R")}).status_code for i in range(70)]
    assert statuses[:55] == [200] * 55 and 429 in statuses
    # Typos don't use up anyone's allowance
    assert form(signup, {"email": "not-an-email", **details("T")}).status_code == 200


def test_confirm_needs_a_button_press(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    link_signup(form, outbox, event_page(client, slug), "e@x.org", "Eve")
    page = outbox.link("e@x.org")
    assert "Is this you" in client.get(page).get_data(as_text=True)
    assert db(app).execute("SELECT status FROM participants WHERE email='e@x.org'").fetchone()[0] == "pending"
    form(page + "/confirm")
    assert db(app).execute("SELECT status FROM participants WHERE email='e@x.org'").fetchone()[0] == "confirmed"


def test_links_are_stored_hashed(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    form(f"/admin/e/{slug}/invite", {"emails": "a@x.org", "send_now": "1"})
    token = outbox.link("a@x.org").rsplit("/", 1)[1]
    dump = "\n".join(db(app).iterdump())
    assert token not in dump
    assert client.get(f"/p/{token}").status_code == 200


def test_removed_person_can_rejoin_after_swap_request(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    pages = three_in_and_drawn(client, form, outbox, slug)
    page = event_page(client, slug)
    link_signup(form, outbox, page, "late@x.org", "Late")
    form(outbox.link("late@x.org") + "/confirm")
    m = re.search(r"/latecomer/(\d+)/ask/(\d+)", event_page(client, slug))
    form(f"/admin/e/{slug}/latecomer/{m.group(1)}/ask/{m.group(2)}")
    form(f"/admin/e/{slug}/p/{m.group(2)}/remove")
    giver_email = db(app).execute("SELECT email FROM participants WHERE id = ?", (int(m.group(2)),)).fetchone()[0]
    resp = form(re.search(r'value="http://test(/join/[\w-]+)"', page).group(1),
                {"email": giver_email, **details("Back again")})
    assert resp.status_code == 200 and "Nearly there" in resp.get_data(as_text=True)


def test_owner_cannot_demote_themselves_and_can_hand_over(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    form(f"/admin/e/{slug}/admins", {"email": "boss@example.org", "role": "viewer"})
    assert db(app).execute("SELECT role FROM event_admins WHERE email='boss@example.org'").fetchone()[0] == "owner"
    form(f"/admin/e/{slug}/admins", {"email": "deputy@x.org", "role": "editor"})
    deputy = db(app).execute("SELECT id FROM event_admins WHERE email='deputy@x.org'").fetchone()[0]
    form(f"/admin/e/{slug}/admins", {"make_owner": deputy})
    roles = dict(db(app).execute("SELECT email, role FROM event_admins").fetchall())
    assert roles == {"boss@example.org": "editor", "deputy@x.org": "owner"}


def test_organisers_take_part_by_default_and_can_opt_out(app, client, form, outbox):
    slug = make_event(client, form, outbox, taking_part="1")
    assert db(app).execute("SELECT status FROM participants WHERE email='boss@example.org'").fetchone()[0] == "invited"
    form(f"/admin/e/{slug}/admins", {"email": "helper@x.org", "role": "editor", "taking_part": "1"})
    added = outbox.to("helper@x.org")[-1]["html"]
    assert "Fill in my tag" in added
    form(f"/admin/e/{slug}/taking-part", {"yes": "0"})
    assert db(app).execute("SELECT status FROM participants WHERE email='boss@example.org'").fetchone()[0] == "declined"
    form(f"/admin/e/{slug}/taking-part", {"yes": "1"})
    assert db(app).execute("SELECT status FROM participants WHERE email='boss@example.org'").fetchone()[0] == "invited"


def test_failed_assignment_emails_are_retried_by_the_tick(app, client, form, outbox, monkeypatch):
    slug = make_event(client, form, outbox)
    real = mail._send_outbox

    def flaky(to, subject, *a):
        if to == "bob@x.org" and "Secret Santa for" in subject:
            raise mail.MailError("boom")
        return real(to, subject, *a)

    monkeypatch.setattr(mail, "_send_outbox", flaky)
    three_in_and_drawn(client, form, outbox, slug)
    assert not any("Secret Santa for" in m["subject"] for m in outbox.to("bob@x.org"))
    assert not any("Names drawn" in m["subject"] for m in outbox.to("boss@example.org"))
    monkeypatch.setattr(mail, "_send_outbox", real)
    timeutil.set_now(timeutil.now().replace(minute=30))
    with app.app_context():
        tick()
    assert any("Secret Santa for" in m["subject"] for m in outbox.to("bob@x.org"))
    assert any("Names drawn" in m["subject"] for m in outbox.to("boss@example.org"))
    with app.app_context():
        tick()
    assert len([m for m in outbox.to("bob@x.org") if "Secret Santa for" in m["subject"]]) == 1


def test_unconfirmed_signup_who_clicks_after_the_draw_becomes_a_latecomer(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    link_signup(form, outbox, event_page(client, slug), "slow@x.org", "Slow")
    three_in_and_drawn(client, form, outbox, slug)
    form(outbox.link("slow@x.org") + "/confirm")
    assert "Latecomers to squeeze in" in event_page(client, slug)


def test_edit_after_draw_tells_the_santa(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    pages = three_in_and_drawn(client, form, outbox, slug)
    santa = next(e for e, p in pages.items() if giftee(client, p) == "Ann")
    form(pages["ann@x.org"] + "/in", details("Ann", likes="New: pottery"))
    assert any("updated their gift tag" in m["subject"] for m in outbox.to(santa))
    assert "New: pottery" in client.get(pages[santa]).get_data(as_text=True)


def test_report_message_reaches_organisers_without_the_sender(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    pages = three_in_and_drawn(client, form, outbox, slug)
    giver = next(e for e, p in pages.items() if giftee(client, p) == "Ann")
    form(pages[giver] + "/ask", {"body": "Something rude"})
    msg_id = db(app).execute("SELECT id FROM messages").fetchone()[0]
    form(pages["ann@x.org"] + f"/report/{msg_id}")
    report = [m for m in outbox.to("boss@example.org") if "reported" in m["subject"]][-1]["html"]
    assert "Something rude" in report
    giver_name = giver.split("@")[0].title()
    assert giver_name not in report and giver not in report
    # The sender can't report their own message
    form(pages[giver] + f"/report/{msg_id}")
    assert len([m for m in outbox.to("boss@example.org") if "reported" in m["subject"]]) == 1


def test_export_has_no_private_details(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    form(f"/admin/e/{slug}/invite", {"emails": "a@x.org", "send_now": "1"})
    form(outbox.link("a@x.org") + "/in", details("Ann", delivery="home", address="1 Secret Lane, N1 1AA"))
    csv_text = client.get(f"/admin/e/{slug}/export.csv").get_data(as_text=True)
    assert "a@x.org" in csv_text and "Secret Lane" not in csv_text and "cheese" not in csv_text


def test_admin_can_fix_email_and_link_follows(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    form(f"/admin/e/{slug}/invite", {"emails": "typo@x.orh", "send_now": "1"})
    pid = db(app).execute("SELECT id FROM participants").fetchone()[0]
    form(f"/admin/e/{slug}/p/{pid}/person", {"name": "Tia", "email": "tia@x.org"})
    assert outbox.to("tia@x.org")
    assert "Tia" in event_page(client, slug)


def test_auto_wipe_after_the_party(app, client, form, outbox):
    slug = make_event(client, form, outbox, wipe_after_days="7")
    three_in_and_drawn(client, form, outbox, slug)
    timeutil.set_now(datetime(2026, 12, 30, 12, tzinfo=timezone.utc))
    with app.app_context():
        tick()
    likes = [r[0] for r in db(app).execute("SELECT likes FROM participants")]
    assert likes and all(v == "" for v in likes)


def test_login_next_and_unknown_post(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    form("/admin/logout")
    assert "next=" in client.get(f"/admin/e/{slug}").headers["Location"]
    form("/admin/login", {"email": "boss@example.org", "next": f"/admin/e/{slug}"})
    token = outbox.link("boss@example.org", r"http://test/admin/login/([\w-]+)")
    assert form(f"/admin/login/{token}").headers["Location"].endswith(f"/admin/e/{slug}")
    assert form("/no/such/page").status_code == 404


# ---------------------------------------------------------------- 26 Oct: anticipating failures

def status_of(app, email):
    return db(app).execute("SELECT status FROM participants WHERE email = ?", (email,)).fetchone()[0]


def test_one_bad_address_does_not_stop_everyone_elses_reminders(app, client, form, outbox, monkeypatch):
    slug = make_event(client, form, outbox)
    form(f"/admin/e/{slug}/invite", {"emails": "a@x.org bad@x.org c@x.org", "send_now": "1"})
    real = mail._send_outbox

    def picky(to, subject, *a):
        if to == "bad@x.org":
            raise mail.MailError("422 rejected")
        return real(to, subject, *a)

    monkeypatch.setattr(mail, "_send_outbox", picky)
    timeutil.set_now(datetime(2026, 11, 8, 10, tzinfo=timezone.utc))
    with app.app_context():
        tick()
    assert any("Reminder" in m["subject"] for m in outbox.to("c@x.org"))


def test_nudges_wait_for_daytime(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    form(f"/admin/e/{slug}/invite", {"emails": "a@x.org", "send_now": "1"})
    timeutil.set_now(datetime(2026, 11, 8, 3, tzinfo=timezone.utc))
    with app.app_context():
        tick()
    assert not any("Reminder" in m["subject"] for m in outbox.to("a@x.org"))
    timeutil.set_now(datetime(2026, 11, 8, 9, tzinfo=timezone.utc))
    with app.app_context():
        tick()
    assert any("Reminder" in m["subject"] for m in outbox.to("a@x.org"))


def test_organisers_are_asked_for_their_tag_not_whether_they_are_in(app, client, form, outbox):
    make_event(client, form, outbox, taking_part="1")
    timeutil.set_now(datetime(2026, 11, 8, 10, tzinfo=timezone.utc))
    with app.app_context():
        tick()
    reminder = outbox.to("boss@example.org")[-1]
    assert reminder["subject"].startswith("Fill in your tag")
    assert "Still deciding" not in reminder["html"]


def test_scanners_cannot_opt_organisers_out_either(app, client, form, outbox, scan):
    make_event(client, form, outbox, taking_part="1")
    timeutil.set_now(datetime(2026, 11, 8, 10, tzinfo=timezone.utc))
    with app.app_context():
        tick()
    scan()
    assert status_of(app, "boss@example.org") == "invited"


def test_people_who_missed_the_draw_can_still_ask_to_join(app, client, form, outbox):
    slug2 = make_event(client, form, outbox)
    form(f"/admin/e/{slug2}/invite", {"emails": "ann@y.org bob@y.org cat@y.org quiet@y.org", "send_now": "1"})
    for e, n in (("ann@y.org", "Ann"), ("bob@y.org", "Bob"), ("cat@y.org", "Cat")):
        form(outbox.link(e) + "/in", details(n))
    form(f"/admin/e/{slug2}/draw")
    quiet = outbox.link("quiet@y.org")
    page = client.get(quiet).get_data(as_text=True)
    assert "We didn't hear from you before the draw" in page and "Count me in" in page
    form(quiet + "/in", details("Quinn"))
    assert status_of(app, "quiet@y.org") == "confirmed"
    assert any("latecomer" in m["subject"] for m in outbox.to("boss@example.org"))


def test_using_the_signup_link_keeps_an_invite_link_working(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    form(f"/admin/e/{slug}/invite", {"emails": "a@x.org", "send_now": "1"})
    invite_link = outbox.link("a@x.org")
    link_signup(form, outbox, event_page(client, slug), "a@x.org", "Ann")
    assert client.get(invite_link).status_code == 200
    form(invite_link + "/confirm")
    assert status_of(app, "a@x.org") == "confirmed"


def test_nobody_reaches_the_draw_without_a_name(app, client, form, outbox):
    slug = make_event(client, form, outbox, taking_part="1")
    from secret_santa import services as s
    with app.app_context():
        e = s.event_by_slug(slug)
        s.confirm(e, s.my_participation(e, "boss@example.org"))
    assert db(app).execute("SELECT name FROM participants WHERE email='boss@example.org'").fetchone()[0] == "Boss"
    pid = db(app).execute("SELECT id FROM participants WHERE email='boss@example.org'").fetchone()[0]
    resp = form(f"/admin/e/{slug}/p/{pid}/person", {"name": "", "email": "boss@example.org"})
    assert "needs a name" in resp.get_data(as_text=True)


def test_a_draw_date_in_the_past_is_refused(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    page = client.get(f"/admin/e/{slug}/edit").get_data(as_text=True)
    assert "Acme" in page
    data = {"org_name": "Acme", "title": "Acme Secret Santa", "budget": "15", "currency": "£",
            "draw_at": "2026-10-01T12:00", "exchange_at": "2026-12-18T15:00"}
    resp = form(f"/admin/e/{slug}/edit", data)
    assert "in the past" in resp.get_data(as_text=True)


def test_removed_people_are_told_why_their_link_stopped(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    form(f"/admin/e/{slug}/invite", {"emails": "a@x.org", "send_now": "1"})
    page = outbox.link("a@x.org")
    pid = db(app).execute("SELECT id FROM participants WHERE email='a@x.org'").fetchone()[0]
    form(f"/admin/e/{slug}/p/{pid}/remove")
    resp = client.get(page)
    assert resp.status_code == 410 and "removed you" in resp.get_data(as_text=True)


def test_ignored_addresses_are_named(app, client, form, outbox):
    slug = make_event(client, form, outbox, allowed_domains="x.org")
    form(f"/admin/e/{slug}/invite", {"emails": "a@x.org someone@example.net", "send_now": "1"})
    assert "someone@example.net" in event_page(client, slug)


# ---------------------------------------------------------------- 26 Oct: insiders

def test_organisers_cannot_redirect_someones_page_to_themselves(app, client, form, outbox):
    slug = make_event(client, form, outbox, allowed_domains="x.org")
    pages = three_in_and_drawn(client, form, outbox, slug)
    bob = db(app).execute("SELECT id FROM participants WHERE email='bob@x.org'").fetchone()[0]
    for target in ("spy@example.net", "spy@x.org"):
        resp = form(f"/admin/e/{slug}/p/{bob}/person", {"name": "Bob", "email": target})
        assert resp.status_code == 200 and outbox.to(target) == []
    assert status_of(app, "bob@x.org") == "confirmed"
    assert "You're buying for" in client.get(pages["bob@x.org"]).get_data(as_text=True)


def test_changing_a_confirmed_email_before_the_draw_tells_the_old_address(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    form(f"/admin/e/{slug}/invite", {"emails": "bob@x.org", "send_now": "1"})
    old_link = outbox.link("bob@x.org")
    form(old_link + "/in", details("Bob", delivery="home", address="1 High St, London N1 1AA"))
    bob = db(app).execute("SELECT id FROM participants WHERE email='bob@x.org'").fetchone()[0]
    form(f"/admin/e/{slug}/p/{bob}/person", {"name": "Bob", "email": "robert@x.org"})
    assert any("email was changed" in m["subject"] for m in outbox.to("bob@x.org"))
    assert client.get(old_link).status_code == 404
    assert client.get(outbox.link("robert@x.org")).status_code == 200


def test_the_confirm_page_shows_what_was_filled_in(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    form(f"/admin/e/{slug}/invite", {"emails": "vic@x.org", "send_now": "1"})
    vic = outbox.link("vic@x.org")
    link_signup(form, outbox, event_page(client, slug), "vic@x.org", "Vic")
    form(re.search(r'value="http://test(/join/[\w-]+)"', event_page(client, slug)).group(1),
         {"email": "vic@x.org", **details("Vic", delivery="home", address="1 Attacker Road, E1 1AA")})
    assert "1 Attacker Road" in client.get(vic).get_data(as_text=True)


def test_export_cannot_smuggle_spreadsheet_formulas(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    form(f"/admin/e/{slug}/invite", {"emails": "e@x.org", "send_now": "1"})
    form(outbox.link("e@x.org") + "/in", details('=HYPERLINK("http://evil","x")'))
    csv_text = client.get(f"/admin/e/{slug}/export.csv").get_data(as_text=True)
    assert "'=HYPERLINK" in csv_text


def test_stuck_assignment_emails_raise_the_alarm_once(app, client, form, outbox, monkeypatch):
    slug = make_event(client, form, outbox)
    real = mail._send_outbox

    def down(to, subject, *a):
        if "Secret Santa for" in subject:
            raise mail.MailError("Resend is down")
        return real(to, subject, *a)

    monkeypatch.setattr(mail, "_send_outbox", down)
    three_in_and_drawn(client, form, outbox, slug)
    timeutil.set_now(datetime(2026, 11, 1, 11, tzinfo=timezone.utc))
    with app.app_context():
        tick()
        tick()
    alarms = [m for m in outbox.to("boss@example.org") if "needs a look" in m["subject"]]
    assert len(alarms) == 1 and "assignment email after an hour" in alarms[0]["html"]


def _drawn_settings(app, client, form, outbox):
    """A drawn event, plus its edit form as it stands, ready to change one thing."""
    slug = make_event(client, form, outbox)
    three_in_and_drawn(client, form, outbox, slug)
    with app.app_context():
        from secret_santa import services as s
        e = s.event_by_slug(slug)
    data = {k: ("" if e[k] is None else str(e[k])) for k in s.EVENT_FIELDS}
    data["draw_at"], data["exchange_at"] = timeutil.to_local_input(e["draw_at"]), timeutil.to_local_input(e["exchange_at"])
    data["reveal_santas"] = "1" if e["reveal_santas"] else ""
    return slug, data


def _event(app, slug):
    with app.app_context():
        from secret_santa import services as s
        return s.event_by_slug(slug)


def _plan_emails(outbox):
    return [m for m in outbox.all() if "Change of plan" in m["subject"]]


def test_moving_the_swap_after_the_draw_tells_everyone_when_asked_to(app, client, form, outbox):
    slug, data = _drawn_settings(app, client, form, outbox)
    data["exchange_at"] = "2026-12-17T15:00"
    form(f"/admin/e/{slug}/edit", dict(data, tell_everyone="yes"))
    changed = [m for m in outbox.to("ann@x.org") if "Change of plan" in m["subject"]]
    assert len(changed) == 1 and "when the gift swap is" in changed[0]["html"]


def test_changing_the_plan_after_the_draw_asks_first_and_saves_nothing(app, client, form, outbox):
    slug, data = _drawn_settings(app, client, form, outbox)
    before = _event(app, slug)["collection_info"]
    data["collection_info"] = "Big black sack, week beginning Monday 7 December"
    resp = form(f"/admin/e/{slug}/edit", data)
    page = resp.get_data(as_text=True)
    assert resp.status_code == 200 and "Email everyone about this?" in page
    assert "how gifts are collected" in page and "Nothing is saved yet" in page
    # The organiser's typing survives the question, and Enter (the first button) means "no".
    assert "Big black sack, week beginning Monday 7 December" in page
    assert page.index('value="no"') < page.index('value="yes"')
    assert _event(app, slug)["collection_info"] == before != data["collection_info"]
    assert _plan_emails(outbox) == []


def test_saving_without_emailing_saves_quietly(app, client, form, outbox):
    slug, data = _drawn_settings(app, client, form, outbox)
    data["collection_info"] = "Big black sack, week beginning Monday 7 December"
    resp = form(f"/admin/e/{slug}/edit", dict(data, tell_everyone="no"))
    assert resp.status_code == 302
    assert _event(app, slug)["collection_info"] == data["collection_info"]
    assert _plan_emails(outbox) == []


def test_other_changes_after_the_draw_save_without_asking(app, client, form, outbox):
    slug, data = _drawn_settings(app, client, form, outbox)
    data["title"] = "A new name for it"
    resp = form(f"/admin/e/{slug}/edit", data)
    assert resp.status_code == 302 and _event(app, slug)["title"] == "A new name for it"
    assert _plan_emails(outbox) == []


def test_resaving_unchanged_settings_after_the_draw_neither_asks_nor_emails(app, client, form, outbox):
    slug, data = _drawn_settings(app, client, form, outbox)
    resp = form(f"/admin/e/{slug}/edit", data)
    assert resp.status_code == 302 and _plan_emails(outbox) == []


def test_changes_before_the_draw_save_without_asking(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    e = _event(app, slug)
    data = {"org_name": e["org_name"], "title": e["title"], "budget": "20", "currency": "£",
            "draw_at": timeutil.to_local_input(e["draw_at"]), "exchange_at": timeutil.to_local_input(e["exchange_at"]),
            "location_name": "Somewhere new", "collection_info": "Anywhere", "reveal_santas": "1"}
    resp = form(f"/admin/e/{slug}/edit", data)
    assert resp.status_code == 302 and _event(app, slug)["budget"] == "20"
    assert _plan_emails(outbox) == []


def test_wipe_leaves_only_who_took_part(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    three_in_and_drawn(client, form, outbox, slug)
    form(f"/admin/e/{slug}/purge", {"confirm": slug})
    for table in ("assignments", "messages", "email_log", "swap_requests"):
        assert db(app).execute(f"SELECT count(*) FROM {table} WHERE event_id = 1").fetchone()[0] == 0, table
    assert db(app).execute("SELECT count(*) FROM participants WHERE likes != '' OR address != ''").fetchone()[0] == 0


def test_participant_forms_work_without_cookies_but_not_without_the_token(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    form(f"/admin/e/{slug}/invite", {"emails": "a@x.org", "send_now": "1"})
    page = outbox.link("a@x.org")
    html = app.test_client().get(page).get_data(as_text=True)
    token = re.search(r'name="csrf" value="([^"]+)"', html).group(1)
    in_app_browser = app.test_client(use_cookies=False)
    assert in_app_browser.post(page + "/in", data={**details("Ann"), "csrf": "wrong"}).status_code == 400
    assert in_app_browser.post(page + "/in", data={**details("Ann"), "csrf": token}).status_code == 302
    assert status_of(app, "a@x.org") == "confirmed"
    # Organiser pages still need the session's token
    assert app.test_client().post(f"/admin/e/{slug}/draw", data={"csrf": token}).status_code == 400


def test_healthz_says_whether_the_tick_is_alive_and_happy(app, client, form, outbox, monkeypatch):
    assert client.get("/healthz").status_code == 503  # never ticked
    with app.app_context():
        tick()
    resp = client.get("/healthz")
    assert resp.status_code == 200 and resp.get_json()["ok"] is True
    assert resp.headers["Cache-Control"] == "no-store"
    timeutil.set_now(datetime(2026, 11, 1, 10, tzinfo=timezone.utc))  # an hour on, no tick since
    assert client.get("/healthz").get_json() == {"ok": False, "reason": "tick not running", "tick_minutes_ago": 60}
    import secret_santa.reminders as r
    monkeypatch.setattr(r, "_stuck", lambda event: ["the draw is stuck"])
    make_event(client, form, outbox)
    with app.app_context():
        tick()
    body = client.get("/healthz").get_json()
    assert body["reason"] == "tick reported problems" and "stuck" not in str(body)


def test_a_late_draw_raises_the_alarm(app, client, form, outbox, monkeypatch):
    slug = make_event(client, form, outbox)
    import secret_santa.reminders as r
    monkeypatch.setattr(r, "_draw_due", lambda event: None)  # as if the draw silently never ran
    timeutil.set_now(datetime(2026, 11, 20, 14, tzinfo=timezone.utc))  # draw was due at 12:00
    with app.app_context():
        tick()
    alarm = [m for m in outbox.to("boss@example.org") if "needs a look" in m["subject"]]
    assert alarm and "hasn" in alarm[0]["html"] and client.get("/healthz").status_code == 503


# ---------------------------------------------------------------- 3 Nov: autofill picking the wrong address

FILL_HELPERS = 'autocomplete="work email" data-lpignore="true" data-1p-ignore data-bwignore'


def email_box(page):
    return re.search(r'<input id="f-email"[^>]*>', page).group(0)


def test_email_boxes_ask_for_work_address_and_keep_email_keyboard(client, form, outbox):
    slug = make_event(client, form, outbox)
    page = client.get(f"/admin/e/{slug}").get_data(as_text=True)
    signup = re.search(r'value="http://test(/join/[\w-]+)"', page).group(1)
    form("/admin/logout")
    for path in ("/admin/login", "/lost", signup):
        box = " ".join(email_box(client.get(path).get_data(as_text=True)).split())
        assert 'type="email"' in box, path  # phones still show the @ keyboard
        for attr in FILL_HELPERS.split():
            assert attr in box, (path, attr)


def test_address_that_worked_is_prefilled(client, form, outbox):
    # Nothing remembered yet: the box starts empty
    assert 'value=""' in email_box(client.get("/admin/login").get_data(as_text=True))

    # Signing in remembers the address on this browser...
    slug = make_event(client, form, outbox)
    form("/admin/logout")  # ...and signing out forgets it again
    assert 'value=""' in email_box(client.get("/admin/login").get_data(as_text=True))
    sign_in(client, form, outbox)
    for path in ("/admin/login", "/lost"):
        assert 'value="boss@example.org"' in email_box(client.get(path).get_data(as_text=True)), path

    # Opening a personal link remembers that person's address, and the sign-up form uses it
    page = client.get(f"/admin/e/{slug}").get_data(as_text=True)
    signup = re.search(r'value="http://test(/join/[\w-]+)"', page).group(1)
    form(f"/admin/e/{slug}/invite", {"emails": "a@x.org", "send_now": "1"})
    form(outbox.link("a@x.org") + "/in", details("Ann"))
    client.get(outbox.link("a@x.org"))
    assert 'value="a@x.org"' in email_box(client.get(signup).get_data(as_text=True))

    # A tampered cookie is ignored, not echoed into the page
    client.set_cookie("known_email", '"><script>x</script>', domain="localhost")
    assert 'value=""' in email_box(client.get("/lost").get_data(as_text=True))


# ---------------------------------------------------------------- 3 Nov: re-inviting an unconfirmed sign-up

def test_inviting_unconfirmed_signup_keeps_tag_and_reminds(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    page = client.get(f"/admin/e/{slug}").get_data(as_text=True)
    signup = re.search(r'value="http://test(/join/[\w-]+)"', page).group(1)
    form(signup, {"email": "jo@x.org", **details("Jo")})
    first_link = outbox.link("jo@x.org")
    assert status_of(app, "jo@x.org") == "pending"

    form(f"/admin/e/{slug}/invite", {"emails": "jo@x.org, new@x.org", "send_now": "1"})
    assert "reminded 1 who signed up" in client.get(f"/admin/e/{slug}").get_data(as_text=True)

    # Jo keeps what she typed and the same link, and gets the "not quite in yet" email, not an invite
    row = db(app).execute("SELECT status, name, likes FROM participants WHERE email = 'jo@x.org'").fetchone()
    assert row == ("pending", "Jo", "Jo likes cheese")
    latest = outbox.to("jo@x.org")[-1]
    assert "not quite in yet" in latest["subject"]
    assert outbox.link("jo@x.org") == first_link
    assert "Jo likes cheese" in client.get(first_link).get_data(as_text=True)  # shown before she locks in
    form(first_link + "/confirm")
    assert status_of(app, "jo@x.org") == "confirmed"

    # Pasting without "send now" leaves her alone
    form(signup, {"email": "kit@x.org", **details("Kit")})
    before = len(outbox.to("kit@x.org"))
    form(f"/admin/e/{slug}/invite", {"emails": "kit@x.org"})
    assert len(outbox.to("kit@x.org")) == before
    assert status_of(app, "kit@x.org") == "pending"


def test_after_a_swap_the_others_asked_and_the_organisers_are_told(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    three_in_and_drawn(client, form, outbox, slug, names=("Ann", "Bob", "Cat", "Dan", "Eve"))
    link_signup(form, outbox, event_page(client, slug), "late@x.org", "Lola Late")
    form(outbox.link("late@x.org") + "/confirm")
    page = event_page(client, slug)
    late_id = re.search(r"/latecomer/(\d+)/ask/", page).group(1)
    asked = re.findall(rf"/latecomer/{late_id}/ask/(\d+)", page)[:3]
    for giver in asked:
        form(f"/admin/e/{slug}/latecomer/{late_id}/ask/{giver}")
    emails = dict(db(app).execute("SELECT id, email FROM participants").fetchall())
    names = dict(db(app).execute("SELECT id, name FROM participants").fetchall())
    swapper, others = emails[int(asked[0])], [emails[int(g)] for g in asked[1:]]
    form(outbox.link(swapper, r"http://test(/swap/[\w-]+)"), {"answer": "yes"})

    for e in others:
        sorted_mail = [m for m in outbox.to(e) if m["subject"] == "All sorted, thank you 🧝"]
        assert len(sorted_mail) == 1
        assert "keep buying for your original person" in sorted_mail[0]["html"]
        assert names[int(asked[0])] not in sorted_mail[0]["html"]  # never says who swapped
        assert not any("Change of plan" in m["subject"] for m in outbox.to(e))
    assert not any("All sorted" in m["subject"] for m in outbox.to(swapper))
    assert not any("All sorted" in m["subject"] for e in emails.values() if e not in others for m in outbox.to(e))

    admin = [m for m in outbox.to("boss@example.org") if "is in the draw" in m["subject"]]
    assert len(admin) == 1 and "Lola Late is in the draw" in admin[0]["subject"]
    assert names[int(asked[0])] not in admin[0]["html"]

    # A late "yes" from someone else changes nothing and sends nothing more
    form(outbox.link(others[0], r"http://test(/swap/[\w-]+)"), {"answer": "yes"})
    assert len([m for m in outbox.to("boss@example.org") if "is in the draw" in m["subject"]]) == 1


def test_a_swap_with_only_one_person_asked_still_tells_the_organisers(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    three_in_and_drawn(client, form, outbox, slug)
    link_signup(form, outbox, event_page(client, slug), "late@x.org", "Late")
    form(outbox.link("late@x.org") + "/confirm")
    m = re.search(r"/latecomer/(\d+)/ask/(\d+)", event_page(client, slug))
    form(f"/admin/e/{slug}/latecomer/{m.group(1)}/ask/{m.group(2)}")
    giver = db(app).execute("SELECT email FROM participants WHERE id = ?", (int(m.group(2)),)).fetchone()[0]
    form(outbox.link(giver, r"http://test(/swap/[\w-]+)"), {"answer": "yes"})
    assert not any("All sorted" in mm["subject"] for mm in outbox.all())
    assert len([mm for mm in outbox.to("boss@example.org") if "is in the draw" in mm["subject"]]) == 1
