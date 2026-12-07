"""Deleting an account and signing in again must not be a way round the rules.

Before this was fixed, the same GitHub account came back as a brand new
person: it could give the second look to its own earlier label, look at the
same label twice, and start the day's allowance and its standing afresh.
"""
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

from test_api_fixtures import *  # noqa: F401,F403
from test_api_fixtures import T0, client_for, csrf, make_settings, sign_in

from sqlalchemy import func, select

from necromancer.contrib import service
from necromancer.db.models import Contribution, MedalAward, Review, User


def raise_one(c, repo, label="COMPLETE", **extra):
    r = c.post("/api/contributions", json={"items": [{"repo": repo, "label": label, **extra}]})
    assert r.status_code == 200, r.text
    return r.json()


def next_look(c):
    item = c.get("/api/review/next").json()["item"]
    assert item is not None
    return item


def delete_account(c):
    r = c.delete("/api/me")
    assert r.status_code == 200, r.text
    return r.json()


def oauth_sign_in(app, code="good"):
    """Sign in through the (fake) GitHub flow: 'good' is alice, GitHub id 101."""
    c = client_for(app)
    r = c.get("/api/auth/login", follow_redirects=False)
    state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
    r = c.get("/api/auth/callback", params={"code": code, "state": state}, follow_redirects=False)
    assert r.status_code == 302, r.text
    c.headers["X-CSRF-Token"] = csrf(c)
    return c


def users(db) -> int:
    with db() as s:
        return s.scalar(select(func.count()).select_from(User))


# ---------------------------------------------------------------------------
# a. No second look at your own earlier label
# ---------------------------------------------------------------------------

def test_cannot_confirm_own_label_after_deleting_and_returning(app, github, db):
    github.add_repo("tiny/tool", gid=1)
    alice = sign_in(app, "alice")
    raise_one(alice, "tiny/tool")
    delete_account(alice)

    again = sign_in(app, "alice")
    assert again.get("/api/review/next").json()["item"] is None
    with db() as s:
        assert s.scalar(select(Contribution.state)) == "pending"
        assert s.scalars(select(Review)).all() == []
    assert users(db) == 1  # the same row came back, not a second person
    assert again.get("/api/me").json()["counts"]["raised"] == 1


def test_cannot_raise_the_same_project_again_after_returning(app, github):
    github.add_repo("tiny/tool", gid=1)
    alice = sign_in(app, "alice")
    raise_one(alice, "tiny/tool")
    delete_account(alice)
    body = raise_one(sign_in(app, "alice"), "tiny/tool", label="DEAD")
    assert body["accepted"] == [] and body["refused"][0]["code"] == "already_marked"


# ---------------------------------------------------------------------------
# b. No second vote on something already looked at
# ---------------------------------------------------------------------------

def test_cannot_look_twice_after_deleting_and_returning(app, github, db):
    github.add_repo("bob/tool", gid=1)
    raise_one(sign_in(app, "bob"), "bob/tool")  # bob's own project: it needs two looks
    alice = sign_in(app, "alice")
    item = next_look(alice)
    r = alice.post("/api/review", json={"ticket": item["ticket"], "label": "COMPLETE"})
    assert r.status_code == 200 and r.json()["state"] == "pending"
    delete_account(alice)

    again = sign_in(app, "alice")
    assert again.get("/api/review/next").json()["item"] is None
    # The ticket from before the deletion buys nothing either.
    r = again.post("/api/review", json={"ticket": item["ticket"], "label": "COMPLETE"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_reviewable"
    with db() as s:
        assert s.scalar(select(func.count()).select_from(Review)) == 1
        assert s.scalar(select(Contribution.state)) == "pending"


# ---------------------------------------------------------------------------
# c. The day's allowance, standing and a ban all carry over
# ---------------------------------------------------------------------------

def test_no_fresh_label_allowance_the_same_day(build, github):
    app = build(contrib_daily_limit=1)
    github.add_repo("tiny/one", gid=1)
    github.add_repo("tiny/two", gid=2)
    alice = sign_in(app, "alice")
    raise_one(alice, "tiny/one")
    delete_account(alice)

    again = sign_in(app, "alice")
    assert again.get("/api/me").json()["allowance"]["remaining"] == 0
    body = raise_one(again, "tiny/two")
    assert body["accepted"] == [] and body["refused"][0]["code"] == "daily_limit"


def test_no_fresh_look_allowance_the_same_day(build, github):
    app = build(contrib_daily_limit=1)
    github.add_repo("tiny/one", gid=1)
    github.add_repo("tiny/two", gid=2)
    raise_one(sign_in(app, "bob"), "tiny/one")
    raise_one(sign_in(app, "carol"), "tiny/two")
    alice = sign_in(app, "alice")
    item = next_look(alice)
    assert alice.post("/api/review", json={"ticket": item["ticket"], "label": "COMPLETE"}).status_code == 200
    delete_account(alice)

    r = sign_in(app, "alice").get("/api/review/next")
    assert r.status_code == 429 and r.json()["error"]["code"] == "daily_limit"


def test_low_standing_carries_over(app, db):
    alice = sign_in(app, "alice")
    with db() as s:
        uid = s.scalar(select(User.id).where(User.login == "alice"))
        for i in range(5):
            s.add(Contribution(user_id=uid, full_name=f"tiny/r{i}", github_id=900 + i, label="COMPLETE",
                               state="rejected", looks_needed=1, created_at=T0 - timedelta(days=3)))
        s.commit()
    assert alice.get("/api/me").json()["standing"]["extra_look"] is True
    delete_account(alice)
    assert sign_in(app, "alice").get("/api/me").json()["standing"]["extra_look"] is True


def test_banned_account_cannot_delete_its_way_out(app, db):
    alice = sign_in(app, "alice")
    boss = sign_in(app, "boss", maintainer=True)
    assert boss.post("/api/admin/users/alice/ban", json={"banned": True}).status_code == 200
    assert alice.delete("/api/me").status_code == 403
    with db() as s:
        assert s.scalar(select(User.is_banned).where(User.login == "alice")) is True


def test_a_ban_on_the_kept_row_still_applies_on_return(app, db):
    delete_account(sign_in(app, "alice"))
    with db() as s:
        s.scalar(select(User)).is_banned = True
        s.commit()
    c = client_for(app)
    r = c.post("/api/auth/dev-login", json={"login": "alice"}, headers={"X-CSRF-Token": csrf(c)})
    assert r.status_code == 403 and "necro_session" not in r.headers.get("set-cookie", "")
    assert users(db) == 1


# ---------------------------------------------------------------------------
# d. Deletion still removes everything personal
# ---------------------------------------------------------------------------

def test_deleted_row_holds_nothing_personal(app, github, db):
    github.add_repo("tiny/tool", gid=1)
    alice = oauth_sign_in(app)
    assert alice.post("/api/me/terms", json={"version": "2026-12-05"}).status_code == 200
    raise_one(alice, "tiny/tool", note="my own note")
    delete_account(alice)
    assert alice.get("/api/me").json()["signed_in"] is False

    with db() as s:
        u = s.scalar(select(User))
        row = {col.name: getattr(u, col.name) for col in User.__table__.columns}
        note = s.scalar(select(Contribution.note))
    assert row["login"] == f"deleted-{row['id']}"
    for field in ("avatar_url", "github_created_at", "last_seen_at", "terms_version", "terms_accepted_at"):
        assert row[field] is None, field
    assert row["is_maintainer"] is False and note is None
    # Not the GitHub id, and not something that gives it away either.
    assert row["github_id"] < 0 and abs(row["github_id"]) != 101 and "101" != str(abs(row["github_id"]))[:3]
    stored = " ".join(str(v) for v in row.values())
    assert "alice" not in stored and "avatars.example" not in stored
    # Exactly these columns exist: a new personal column would need scrubbing too.
    assert set(row) == {"id", "github_id", "login", "avatar_url", "github_created_at", "created_at",
                        "last_seen_at", "terms_version", "terms_accepted_at", "is_banned", "is_maintainer"}


def test_marker_is_keyed_one_way_and_out_of_the_way():
    a = service.tombstone_id("secret-one", 101)
    assert a == service.tombstone_id("secret-one", 101)
    assert a != service.tombstone_id("secret-two", 101)   # useless without the server secret
    assert a != service.tombstone_id("secret-one", 102)
    # Negative, so no sign-in matches it; far below the old "-row id" placeholders; fits a 64-bit column.
    assert -(2**63) <= a <= -(2**62)


def test_others_see_no_name_for_the_deleted_person(app, github):
    github.add_repo("tiny/tool", gid=1)
    raise_one(sign_in(app, "bob"), "tiny/tool")
    alice = sign_in(app, "alice")
    item = next_look(alice)
    r = alice.post("/api/review", json={"ticket": item["ticket"], "label": "DEAD", "note": "looks dead to me"})
    assert r.status_code == 200 and r.json()["state"] == "disputed"
    delete_account(alice)

    boss = sign_in(app, "boss", maintainer=True)
    text = boss.get("/api/admin/disputes").text
    looks = boss.get("/api/admin/disputes").json()["disputes"][0]["looks"]
    assert looks[0]["by"].startswith("deleted-") and looks[0]["note"] is None
    assert "alice" not in text
    assert boss.post("/api/admin/users/alice/ban").status_code == 404


def test_returning_through_github_gets_fresh_profile_and_old_labels(app, github, db):
    github.add_repo("tiny/tool", gid=1)
    alice = oauth_sign_in(app)
    assert alice.post("/api/me/terms", json={"version": "2026-12-05"}).status_code == 200
    raise_one(alice, "tiny/tool", note="my own note")
    delete_account(alice)

    again = oauth_sign_in(app)
    me = again.get("/api/me").json()
    assert me["user"]["login"] == "alice" and me["user"]["avatar_url"] == "https://avatars.example/a"
    assert me["terms"]["accepted"] is False          # the house rules are asked again
    assert me["counts"]["raised"] == 1
    export = again.get("/api/me/export").json()
    assert export["account"]["github_id"] == 101
    assert export["contributions"][0]["repo"] == "tiny/tool" and export["contributions"][0]["note"] is None
    with db() as s:
        u = s.scalar(select(User))
        assert (u.github_id, u.login) == (101, "alice") and u.github_created_at.year == 2015
    assert users(db) == 1


def test_somebody_else_is_not_mistaken_for_the_deleted_person(app, github, db):
    github.add_repo("tiny/tool", gid=1)
    alice = sign_in(app, "alice")
    raise_one(alice, "tiny/tool")
    delete_account(alice)
    carol = sign_in(app, "carol")
    assert carol.get("/api/me").json()["counts"]["raised"] == 0
    assert carol.get("/api/review/next").json()["item"] is not None
    assert users(db) == 2


def test_medals_come_back_with_the_confirmed_labels(app, github, db):
    github.add_repo("tiny/tool", gid=1)
    alice = sign_in(app, "alice")
    raise_one(alice, "tiny/tool")
    bob = sign_in(app, "bob")
    item = next_look(bob)
    assert bob.post("/api/review", json={"ticket": item["ticket"], "label": "COMPLETE"}).json()["state"] == "confirmed"
    delete_account(alice)
    with db() as s:
        assert s.scalars(select(MedalAward)).all() == []
    me = sign_in(app, "alice").get("/api/me").json()
    assert [m["id"] for m in me["medals"]["earned"]] == ["first-shovel"]


def test_session_from_before_the_deletion_stays_dead(app, clock):
    alice = sign_in(app, "alice")
    old = alice.cookies.get("necro_session")
    assert old
    delete_account(alice)
    clock.advance(minutes=5)
    assert sign_in(app, "alice").get("/api/me").json()["signed_in"] is True

    thief = client_for(app)
    thief.cookies.set("necro_session", old)
    assert thief.get("/api/me").json()["signed_in"] is False
    assert thief.get("/api/me/export").status_code == 401


def test_changing_the_server_secret_breaks_the_link_but_nothing_else(db, github, clock, tmp_path):
    first = app_with(db, github, clock, tmp_path, session_secret="first-secret-" + "a" * 32)
    second = app_with(db, github, clock, tmp_path, session_secret="second-secret-" + "b" * 32)
    delete_account(sign_in(first, "alice"))
    delete_account(sign_in(second, "alice"))  # not recognised: a fresh row, deleted without an error
    assert users(db) == 2
    # Changed and changed back while a second row is live: the old row already
    # carries this person's marker, and deleting the live one must not crash on it.
    sign_in(second, "alice")                  # recognised by the second secret: its row is live again
    delete_account(sign_in(first, "alice"))   # the first secret would give the marker the first row holds
    with db() as s:
        ids = s.scalars(select(User.github_id)).all()
    assert len(ids) == 2 and all(i < 0 for i in ids)


# ---------------------------------------------------------------------------
# ACCOUNT_LINK_SECRET: a key of its own for the marker
# ---------------------------------------------------------------------------

SESSION_A, SESSION_B, LINK = "session-a-" + "a" * 32, "session-b-" + "b" * 32, "link-" + "c" * 32


def app_with(db, github, clock, tmp_path, **settings):
    import httpx

    from necromancer.api.app import create_app

    return create_app(make_settings(tmp_path, **settings), session_factory=db, clock=clock,
                      github_transport=httpx.MockTransport(github.handler), serve_site=False)


def test_marker_uses_the_link_secret_when_set(db, github, clock, tmp_path):
    app = app_with(db, github, clock, tmp_path, session_secret=SESSION_A, account_link_secret=LINK)
    assert app.state.ctx.account_link_key == LINK
    delete_account(oauth_sign_in(app))  # alice, GitHub id 101
    with db() as s:
        marker = s.scalar(select(User.github_id))
    assert marker == service.tombstone_id(LINK, 101) != service.tombstone_id(SESSION_A, 101)


def test_marker_falls_back_to_the_session_secret(db, github, clock, tmp_path):
    for blank in ({}, {"account_link_secret": ""}):
        app = app_with(db, github, clock, tmp_path, session_secret=SESSION_A, **blank)
        assert app.state.ctx.account_link_key == SESSION_A
    delete_account(oauth_sign_in(app))
    with db() as s:
        assert s.scalar(select(User.github_id)) == service.tombstone_id(SESSION_A, 101)
    assert oauth_sign_in(app).get("/api/me").json()["signed_in"] is True
    assert users(db) == 1


def test_changing_the_session_secret_keeps_the_link_when_a_link_secret_is_set(db, github, clock, tmp_path):
    github.add_repo("tiny/tool", gid=1)
    first = app_with(db, github, clock, tmp_path, session_secret=SESSION_A, account_link_secret=LINK)
    alice = sign_in(first, "alice")
    raise_one(alice, "tiny/tool")
    delete_account(alice)

    second = app_with(db, github, clock, tmp_path, session_secret=SESSION_B, account_link_secret=LINK)
    again = sign_in(second, "alice")
    assert users(db) == 1
    assert again.get("/api/me").json()["counts"]["raised"] == 1
    assert again.get("/api/review/next").json()["item"] is None


def test_export_says_what_is_kept_after_deleting(app):
    data = sign_in(app, "alice").get("/api/me/export").json()
    assert "IP address" in data["not_held"]
    assert "marker" in data["kept_if_you_delete"] and "only by the server" in data["kept_if_you_delete"]
