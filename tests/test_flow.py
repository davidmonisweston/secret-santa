"""End to end: organiser sets up, people join both ways, draw, buy, Q&A,
latecomer swap, leaver, reminders. Checks organisers never see pairings."""
import re
from datetime import datetime, timedelta, timezone

from secret_santa import timeutil
from secret_santa.reminders import tick


def sign_in(client, form, outbox, email="boss@example.org"):
    form("/admin/login", {"email": email})
    token = outbox.link(email, r"http://test/admin/login/([\w-]+)")
    resp = form(f"/admin/login/{token}")
    assert resp.status_code == 302


def make_event(client, form, outbox, **over):
    sign_in(client, form, outbox)
    data = {"org_name": "Acme", "title": "Acme Secret Santa", "budget": "15", "currency": "£",
            "draw_at": "2026-11-20T12:00", "exchange_at": "2026-12-18T15:00",
            "location_name": "The office", "collection_info": "Under the tree", "guidelines": "",
            "allowed_domains": "", "reveal_santas": "1", **over}
    resp = form("/admin/new", data)
    assert resp.status_code == 302, resp.data
    return resp.headers["Location"].rsplit("/", 1)[1]


def details(name, **over):
    return {"name": name, "likes": f"{name} likes cheese", "dislikes": "", "wishlist_url": "",
            "sizes": "", "delivery": "venue", "address": "", **over}


def test_full_run(app, client, form, outbox, scan):
    slug = make_event(client, form, outbox)
    page = client.get(f"/admin/e/{slug}").get_data(as_text=True)
    signup = re.search(r'value="http://test(/join/[\w-]+)"', page).group(1)

    # Provisional list: two say yes, one says no, one ignores us
    form(f"/admin/e/{slug}/invite", {"emails": "a@x.org, b@x.org\nCee <c@x.org>; d@x.org", "send_now": "1"})
    assert len(outbox.to("a@x.org")) == 1
    scan()  # invites, and the organiser's sign-in email
    form(outbox.link("a@x.org") + "/in", details("Ann"))
    form(outbox.link("b@x.org") + "/in", details("Bob", delivery="home", address="1 High St, London N1 1AA"))
    form(outbox.link("c@x.org") + "/out")

    # Sign-up link: pending until they click the email
    form(signup, {"email": "e@x.org", **details("Eve")})
    form(signup, {"email": "f@x.org", **details("Fay")})
    assert "Not clicked" in client.get(f"/admin/e/{slug}").get_data(as_text=True)
    scan()  # "confirm your sign-up" emails, before anyone clicks
    form(outbox.link("e@x.org") + "/confirm")
    form(outbox.link("f@x.org") + "/confirm")

    # Reminders: d@ was ignored for a week, c@ said no and must hear nothing more
    timeutil.set_now(datetime(2026, 11, 8, 10, tzinfo=timezone.utc))
    before_c = len(outbox.to("c@x.org"))
    with app.app_context():
        tick()
        tick()
    assert any("Reminder" in m["subject"] for m in outbox.to("d@x.org"))
    assert len([m for m in outbox.to("d@x.org") if "Reminder" in m["subject"]]) == 1
    assert len(outbox.to("c@x.org")) == before_c
    scan()  # reminders

    # Draw day: automatic
    timeutil.set_now(datetime(2026, 11, 20, 12, 5, tzinfo=timezone.utc))
    with app.app_context():
        tick()
    people = {"a@x.org": "Ann", "b@x.org": "Bob", "e@x.org": "Eve", "f@x.org": "Fay"}
    pages = {}
    for email in people:
        assert any("Secret Santa for" in m["subject"] for m in outbox.to(email))
        pages[email] = outbox.link(email)
    assert not any("Secret Santa for" in m["subject"] for m in outbox.to("d@x.org"))
    scan()  # assignments: the "I've bought it" link must not mark anything bought

    # Organiser page must never reveal who has whom
    admin_html = client.get(f"/admin/e/{slug}").get_data(as_text=True)
    assert "in the draw" in admin_html
    for email, name in people.items():
        mine = client.get(pages[email]).get_data(as_text=True)
        assert "You're buying for" in mine
        got = re.search(r'id="giftee">([^<]+)<', mine).group(1)
        assert got != name and got in people.values()
        assert f"likes cheese" in mine
    assert "1 High St" not in admin_html

    # Bob's Santa sees his address; the others don't
    bob_santa = [e for e in people if "1 High St" in client.get(pages[e]).get_data(as_text=True)]
    assert len(bob_santa) == 1

    # Buying: email link GET doesn't mutate, POST does
    ann = pages["a@x.org"]
    client.get(ann + "/bought")
    assert "😇 Bought!" not in client.get(ann).get_data(as_text=True)
    form(ann + "/bought")
    assert "Bought!" in client.get(ann).get_data(as_text=True)

    # Anonymous Q&A
    form(pages["e@x.org"] + "/ask", {"body": "Dark or milk?"})
    eve_recipient = re.search(r'id="giftee">([^<]+)<', client.get(pages["e@x.org"]).get_data(as_text=True)).group(1)
    rec_email = next(e for e, n in people.items() if n == eve_recipient)
    q = [m for m in outbox.to(rec_email) if "question" in m["subject"]][-1]
    assert "Dark or milk?" in q["html"] and "Eve" not in q["html"]
    form(pages[rec_email] + "/reply", {"body": "Dark!"})
    assert "Dark!" in client.get(pages["e@x.org"]).get_data(as_text=True)
    scan()  # question and answer emails

    # Buy reminders: 21 days out, everyone except Ann, once only
    timeutil.set_now(datetime(2026, 11, 27, 16, tzinfo=timezone.utc))
    with app.app_context():
        tick()
        tick()
    assert not any("Bought anything" in m["subject"] for m in outbox.to("a@x.org"))
    assert len([m for m in outbox.to("b@x.org") if "Bought anything" in m["subject"]]) == 1

    # Latecomer joins via link; admin asks someone who hasn't bought to swap
    form(signup, {"email": "g@x.org", **details("Gus")})
    form(outbox.link("g@x.org") + "/confirm")
    assert any("latecomer" in m["subject"] for m in outbox.to("boss@example.org"))
    admin_html = client.get(f"/admin/e/{slug}").get_data(as_text=True)
    assert "Latecomers to squeeze in" in admin_html
    gus_id = re.search(r"/latecomer/(\d+)/ask/(\d+)", admin_html)
    candidates = re.findall(rf"/latecomer/{gus_id.group(1)}/ask/(\d+)", admin_html)
    with app.app_context():
        from secret_santa.db import connect
        conn = connect(app.config["DATABASE"])
        ann_id = conn.execute("SELECT id FROM participants WHERE email='a@x.org'").fetchone()["id"]
        conn.close()
    assert str(ann_id) not in candidates  # Ann already bought
    form(f"/admin/e/{slug}/latecomer/{gus_id.group(1)}/ask/{candidates[0]}")
    swapper_email = next(e for e in people if any("favour" in m["subject"] for m in outbox.to(e)))
    swap_path = outbox.link(swapper_email, r"http://test(/swap/[\w-]+)")
    scan()  # swap request: opening it must not answer it
    old = re.search(r'id="giftee">([^<]+)<', client.get(pages[swapper_email]).get_data(as_text=True)).group(1)
    assert "Fancy a swap" in client.get(swap_path).get_data(as_text=True)
    form(swap_path, {"answer": "yes"})
    assert re.search(r'id="giftee">([^<]+)<', client.get(pages[swapper_email]).get_data(as_text=True)).group(1) == "Gus"
    gus_page = outbox.link("g@x.org")
    assert re.search(r'id="giftee">([^<]+)<', client.get(gus_page).get_data(as_text=True)).group(1) == old

    # Leaver: Fay drops out, only her Santa's assignment changes
    with app.app_context():
        conn = connect(app.config["DATABASE"])
        fay = conn.execute("SELECT id FROM participants WHERE email='f@x.org'").fetchone()["id"]
        conn.close()
    form(f"/admin/e/{slug}/p/{fay}/remove")
    pages["g@x.org"] = gus_page
    del pages["f@x.org"]
    names = {}
    for email, path in pages.items():
        names[email] = re.search(r'id="giftee">([^<]+)<', client.get(path).get_data(as_text=True)).group(1)
    assert "Fay" not in names.values()
    assert len(set(names.values())) == len(names)

    # After the party: thanks and reveal
    timeutil.set_now(datetime(2026, 12, 19, 12, tzinfo=timezone.utc))
    with app.app_context():
        tick()
    assert any("Did Santa deliver" in m["subject"] for m in outbox.to("a@x.org"))
    assert scan() > 10  # after-party emails, and every earlier link again after the party
    ann_page = client.get(ann).get_data(as_text=True)
    assert "Your Santa was…" in ann_page
    form(ann + "/reply", {"body": "Love it!", "kind": "thanks"})


def test_viewer_cannot_edit_and_csrf_required(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    form(f"/admin/e/{slug}/admins", {"email": "watcher@x.org", "role": "viewer"})
    assert client.post(f"/admin/e/{slug}/invite", data={"emails": "z@x.org"}).status_code == 400
    form("/admin/logout")
    sign_in(client, form, outbox, "watcher@x.org")
    assert client.get(f"/admin/e/{slug}").status_code == 200
    assert form(f"/admin/e/{slug}/invite", {"emails": "z@x.org"}).status_code == 403
    assert form(f"/admin/e/{slug}/draw").status_code == 403


def test_strangers_cannot_sign_in(app, client, form, outbox):
    form("/admin/login", {"email": "random@x.org"})
    assert outbox.to("random@x.org") == []


def test_domain_lock_and_validation(app, client, form, outbox):
    slug = make_event(client, form, outbox, allowed_domains="x.org")
    page = client.get(f"/admin/e/{slug}").get_data(as_text=True)
    signup = re.search(r'value="http://test(/join/[\w-]+)"', page).group(1)
    resp = form(signup, {"email": "me@example.net", **details("Me")})
    assert "Use your work email" in resp.get_data(as_text=True)
    resp = form(signup, {"email": "me@x.org", **details("Me", delivery="home", address="")})
    assert "full address" in resp.get_data(as_text=True)


def test_paste_keeps_names_and_email_out_button(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    form(f"/admin/e/{slug}/invite", {"emails": 'Jo Bloggs <jo@x.org>, "Sam Smith" <sam@x.org>\npat@x.org', "send_now": "1"})
    page = client.get(f"/admin/e/{slug}").get_data(as_text=True)
    assert "Jo Bloggs" in page and "Sam Smith" in page
    invite = outbox.to("pat@x.org")[-1]["html"]
    out = re.search(r"http://test(/p/[\w-]+/out)", invite).group(1)
    client.get(out)  # a mail scanner following the link must not opt anyone out
    client.head(out)  # nor one that only checks it (Flask answers HEAD with the GET view)
    assert "Sitting this one out?" in client.get(out).get_data(as_text=True)
    form(out)
    assert "You're out" in client.get(out.rsplit("/", 1)[0]).get_data(as_text=True)


def test_answer_email_quotes_the_question(app, client, form, outbox):
    slug = make_event(client, form, outbox)
    form(f"/admin/e/{slug}/invite", {"emails": "a@x.org b@x.org c@x.org", "send_now": "1"})
    pages = {}
    for e, n in (("a@x.org", "Ann"), ("b@x.org", "Bob"), ("c@x.org", "Cat")):
        pages[e] = outbox.link(e)
        form(pages[e] + "/in", details(n))
    form(f"/admin/e/{slug}/draw")
    form(pages["a@x.org"] + "/ask", {"body": "Tea or coffee?"})
    html = client.get(pages["a@x.org"]).get_data(as_text=True)
    rec = re.search(r'id="giftee">([^<]+)<', html).group(1)
    rec_email = {"Bob": "b@x.org", "Cat": "c@x.org"}[rec]
    form(pages[rec_email] + "/reply", {"body": "Tea please"})
    reply = [m for m in outbox.to("a@x.org") if "answered" in m["subject"]][-1]["html"]
    assert "Tea or coffee?" in reply and "Tea please" in reply


def test_expired_link_page_can_request_a_fresh_one(app, client, form, outbox):
    form("/admin/login", {"email": "boss@example.org"})
    token = outbox.link("boss@example.org", r"http://test/admin/login/([\w-]+)")
    form(f"/admin/login/{token}")
    form("/admin/logout")
    page = form(f"/admin/login/{token}").get_data(as_text=True)  # used already
    assert "expired" in page
    assert 'action="/admin/login"' in page
    form("/admin/login", {"email": "boss@example.org"})
    fresh = outbox.link("boss@example.org", r"http://test/admin/login/([\w-]+)")
    assert fresh != token
    assert form(f"/admin/login/{fresh}").status_code == 302
