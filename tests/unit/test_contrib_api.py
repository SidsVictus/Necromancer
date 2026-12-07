"""Contributing over HTTP: lookup, raising, the second look, maintainers, accounts."""
from test_api_fixtures import *  # noqa: F401,F403
from test_api_fixtures import add_pool_repo, client_for, sign_in

from sqlalchemy import select

from necromancer.db.models import Contribution, MedalAward, Repo, Review, User


def raise_one(c, repo, label="COMPLETE", **extra):
    r = c.post("/api/contributions", json={"items": [{"repo": repo, "label": label, **extra}]})
    assert r.status_code == 200, r.text
    return r.json()


def look(c, label, expect_repo=None):
    nxt = c.get("/api/review/next").json()
    assert nxt["item"] is not None, nxt
    if expect_repo:
        assert nxt["item"]["repo"]["full_name"] == expect_repo
    r = c.post("/api/review", json={"ticket": nxt["item"]["ticket"], "label": label})
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------------------
# Lookup
# ---------------------------------------------------------------------------

def test_lookup_needs_sign_in(app, github):
    github.add_repo("tiny/tool", gid=1)
    assert client_for(app).get("/api/lookup?repo=tiny/tool").status_code == 401


def test_lookup_new_project(app, github):
    github.add_repo("tiny/tool", gid=1)
    c = sign_in(app)
    body = c.get("/api/lookup", params={"repo": "https://github.com/tiny/tool"}).json()
    assert body["allowed"] is True and body["refusal"] is None
    assert body["repo"]["stars"] == 12 and body["repo"]["readme_start"].startswith("# Hello")
    assert body["pool"] == {"in_pool": False, "status": None, "already_marked": None}
    assert body["own"] is False


def test_lookup_is_cached(app, github):
    github.add_repo("tiny/tool", gid=1)
    c = sign_in(app)
    c.get("/api/lookup?repo=tiny/tool")
    c.get("/api/lookup?repo=Tiny/Tool")
    assert github.calls.count("GET /repos/tiny/tool") == 1


def test_lookup_in_pool_shows_verdict(app, github, db):
    github.add_repo("tiny/tool", gid=1)
    add_pool_repo(db, "tiny/tool", gid=1, status="MAINTAINED", classified_by="legacy")
    body = sign_in(app).get("/api/lookup?repo=tiny/tool").json()
    assert body["pool"]["in_pool"] is True and body["pool"]["status"] == "MAINTAINED"


def test_lookup_refusals(app, github):
    github.add_repo("big/star", gid=2, stars=9000)
    github.add_repo("a/fork", gid=3, fork=True)
    github.add_repo("a/empty", gid=4, archived=True, size=0)
    github.add_repo("a/private", gid=5, private=True)
    c = sign_in(app)
    assert c.get("/api/lookup?repo=big/star").json()["refusal"]["code"] == "too_famous"
    assert c.get("/api/lookup?repo=a/fork").json()["refusal"]["code"] == "fork"
    assert c.get("/api/lookup?repo=a/empty").json()["refusal"]["code"] == "empty"
    assert c.get("/api/lookup?repo=a/private").status_code == 404
    assert c.get("/api/lookup?repo=no/where").json()["error"]["code"] == "not_found"
    assert c.get("/api/lookup?repo=https://gitlab.com/a/b").json()["error"]["code"] == "not_github"


def test_lookup_when_github_rations_us(app, github):
    github.add_repo("tiny/tool", gid=1)
    github.rate_limited = True
    r = sign_in(app).get("/api/lookup?repo=tiny/tool")
    assert r.status_code == 503 and r.json()["error"]["code"] == "github_busy"


def test_lookup_without_server_token(build, github):
    app = build(github_tokens="")
    r = sign_in(app).get("/api/lookup?repo=tiny/tool")
    assert r.status_code == 503 and r.json()["error"]["code"] == "lookup_unavailable"


# ---------------------------------------------------------------------------
# Raising
# ---------------------------------------------------------------------------

def test_contribution_stores_community_repo(app, github, db):
    github.add_repo("tiny/tool", gid=1)
    out = raise_one(sign_in(app), "tiny/tool", note="Small and finished.")
    assert out["accepted"][0]["state"] == "pending" and out["accepted"][0]["looks_needed"] == 1
    assert out["refused"] == []
    with db() as s:
        repo = s.scalar(select(Repo))
        assert (repo.source, repo.status, repo.github_id, repo.stars) == ("community", "UNKNOWN", 1, 12)
        assert repo.readme.startswith("# Hello")
        c = s.scalar(select(Contribution))
        assert (c.label, c.note, c.repo_id) == ("COMPLETE", "Small and finished.", repo.id)


def test_contribution_to_pool_repo_links_it(app, db):
    add_pool_repo(db, "pool/repo", gid=9)
    raise_one(sign_in(app), "pool/repo", label="DEAD")
    with db() as s:
        assert s.scalar(select(Repo.source)) == "sampler"
        assert len(s.scalars(select(Repo)).all()) == 1


def test_contribution_refusals_per_item(app, github, db):
    github.add_repo("tiny/tool", gid=1)
    github.add_repo("big/star", gid=2, stars=6000)
    add_pool_repo(db, "pool/famous", gid=8, stars=7000)
    c = sign_in(app)
    r = c.post("/api/contributions", json={"items": [
        {"repo": "tiny/tool", "label": "COMPLETE"},
        {"repo": "tiny/tool", "label": "DEAD"},
        {"repo": "big/star", "label": "COMPLETE"},
        {"repo": "pool/famous", "label": "COMPLETE"},
        {"repo": "no/where", "label": "COMPLETE"},
        {"repo": "a/b", "label": "UNKNOWN"},
        {"repo": "a/c", "label": "DEAD", "note": "visit https://spam.example"},
    ]}).json()
    assert [a["repo"] for a in r["accepted"]] == ["tiny/tool"]
    codes = [x["code"] for x in r["refused"]]
    assert codes == ["duplicate", "too_famous", "too_famous", "not_found", "bad_label", "note_not_plain"]
    again = raise_one(c, "tiny/tool")
    assert again["refused"][0]["code"] == "already_marked"


def test_bare_list_body_is_accepted(app, github):
    github.add_repo("tiny/tool", gid=1)
    r = sign_in(app).post("/api/contributions", json=[{"repo": "tiny/tool", "label": "MAINTAINED"}])
    assert r.status_code == 200 and len(r.json()["accepted"]) == 1


def test_batch_cap(app):
    items = [{"repo": f"a/r{i}", "label": "DEAD"} for i in range(26)]
    r = sign_in(app).post("/api/contributions", json={"items": items})
    assert r.status_code == 400 and r.json()["error"]["code"] == "batch_too_big"
    assert sign_in(app, "x2").post("/api/contributions", json={"items": []}).json()["error"]["code"] == "empty_batch"


def test_terms_required(app, github):
    github.add_repo("tiny/tool", gid=1)
    c = sign_in(app, terms=False)
    r = c.post("/api/contributions", json={"items": [{"repo": "tiny/tool", "label": "DEAD"}]})
    assert r.status_code == 403 and r.json()["error"]["code"] == "terms"
    assert c.post("/api/me/terms", json={"version": "old"}).status_code == 409
    assert c.get("/api/me").json()["terms"]["accepted"] is False


def test_young_account_refused(app, github):
    github.add_repo("tiny/tool", gid=1)
    c = sign_in(app, age_days=3)
    r = c.post("/api/contributions", json={"items": [{"repo": "tiny/tool", "label": "DEAD"}]})
    assert r.status_code == 403 and r.json()["error"]["code"] == "account_age"
    assert github.calls == []  # refused before asking GitHub
    assert c.get("/api/me").json()["can_contribute"] is False


def test_own_project_needs_two_looks(app, github):
    github.add_repo("digger/mine", gid=1)
    github.add_repo("other/claimed", gid=2)
    c = sign_in(app, "digger")
    assert raise_one(c, "digger/mine")["accepted"][0]["looks_needed"] == 2  # checked, not trusted
    out = raise_one(c, "other/claimed", is_owner=True)
    assert out["accepted"][0]["looks_needed"] == 2  # the tick can add caution


def test_daily_caps_across_a_fake_clock(app, github, clock):
    for i in range(12):
        github.add_repo(f"o/r{i}", gid=100 + i)
    young = sign_in(app, "youngster", age_days=10)  # new account: 10 a day
    items = [{"repo": f"o/r{i}", "label": "DEAD"} for i in range(12)]
    out = young.post("/api/contributions", json={"items": items}).json()
    assert len(out["accepted"]) == 10 and [r["code"] for r in out["refused"]] == ["daily_limit"] * 2
    assert out["remaining_today"] == 0
    me = young.get("/api/me").json()
    assert me["allowance"]["remaining"] == 0 and me["allowance"]["resets_at"] == "2026-12-06T00:00:00Z"
    clock.advance(hours=11, minutes=59)  # 23:59 the same day
    assert raise_one(young, "o/r10")["refused"][0]["code"] == "daily_limit"
    clock.advance(minutes=2)  # past midnight UTC
    assert len(raise_one(young, "o/r10")["accepted"]) == 1
    assert young.get("/api/me").json()["allowance"]["remaining"] == 9


def test_old_account_gets_full_allowance(build, github):
    app = build(contrib_daily_limit=3)
    for i in range(4):
        github.add_repo(f"o/r{i}", gid=100 + i)
    c = sign_in(app)
    out = c.post("/api/contributions", json={"items": [{"repo": f"o/r{i}", "label": "DEAD"} for i in range(4)]}).json()
    assert len(out["accepted"]) == 3


def test_banned_user_is_refused_everywhere(app, db, github):
    github.add_repo("tiny/tool", gid=1)
    c = sign_in(app, "rogue")
    with db() as s:
        s.scalar(select(User).where(User.login == "rogue")).is_banned = True
        s.commit()
    assert c.post("/api/contributions", json={"items": [{"repo": "tiny/tool", "label": "DEAD"}]}).status_code == 403
    assert c.get("/api/review/next").status_code == 403


def test_mine_lists_my_labels(app, github):
    github.add_repo("tiny/tool", gid=1)
    c = sign_in(app)
    raise_one(c, "tiny/tool", note="ok")
    body = c.get("/api/contributions/mine").json()
    assert body["total"] == 1 and body["contributions"][0]["state"] == "pending"
    assert body["contributions"][0]["looks_received"] == 0


# ---------------------------------------------------------------------------
# The second look
# ---------------------------------------------------------------------------

def test_review_hides_the_first_label_and_confirms(app, github, db):
    github.add_repo("tiny/tool", gid=1)
    alice = sign_in(app, "alice")
    raise_one(alice, "tiny/tool", label="COMPLETE", note="secret opinion")
    bob = sign_in(app, "bob")
    nxt = bob.get("/api/review/next").json()["item"]
    text = str(nxt)
    assert "COMPLETE" not in text and "secret opinion" not in text and "alice" not in text
    r = bob.post("/api/review", json={"ticket": nxt["ticket"], "label": "MAINTAINED"}).json()
    assert r == {"recorded": True, "agreed": True, "state": "confirmed", "effect": "applied"}
    with db() as s:
        repo = s.scalar(select(Repo))
        assert (repo.status, repo.classified_by) == ("COMPLETE", "community")
        assert s.scalar(select(MedalAward.medal)) == "first-shovel"
    me = alice.get("/api/me").json()
    assert me["counts"]["confirmed"] == 1 and me["medals"]["earned"][0]["name"] == "First Shovel"
    assert me["medals"]["next"]["name"] == "Gravedigger"
    assert bob.get("/api/me").json()["counts"]["looks"] == 1


def test_contributor_never_reviews_own_label(app, github):
    github.add_repo("tiny/tool", gid=1)
    alice = sign_in(app, "alice")
    raise_one(alice, "tiny/tool")
    assert alice.get("/api/review/next").json()["item"] is None


def test_repo_owner_never_reviews_their_repo(app, github):
    github.add_repo("bob/tool", gid=1)
    raise_one(sign_in(app, "alice"), "bob/tool")
    assert sign_in(app, "bob").get("/api/review/next").json()["item"] is None
    assert sign_in(app, "carol").get("/api/review/next").json()["item"] is not None


def test_people_who_labelled_the_same_repo_are_not_handed_it(app, github):
    github.add_repo("tiny/tool", gid=1)
    raise_one(sign_in(app, "alice"), "tiny/tool")
    bob = sign_in(app, "bob")
    raise_one(bob, "tiny/tool", label="DEAD")
    assert bob.get("/api/review/next").json()["item"] is None


def test_no_second_look_by_the_same_person(app, github):
    github.add_repo("digger/mine", gid=1)
    raise_one(sign_in(app, "digger"), "digger/mine")  # own project: needs two
    bob = sign_in(app, "bob")
    assert look(bob, "COMPLETE")["state"] == "pending"
    assert bob.get("/api/review/next").json()["item"] is None


def test_own_project_confirmed_after_two_looks(app, github, db):
    github.add_repo("digger/mine", gid=1)
    raise_one(sign_in(app, "digger"), "digger/mine", label="MAINTAINED")
    assert look(sign_in(app, "bob"), "COMPLETE")["state"] == "pending"
    assert look(sign_in(app, "carol"), "MAINTAINED")["state"] == "confirmed"
    with db() as s:
        assert s.scalar(select(Repo.status)) == "MAINTAINED"


def test_disagreement_disputes_then_more_looks_settle(app, github, db):
    github.add_repo("tiny/tool", gid=1)
    raise_one(sign_in(app, "alice"), "tiny/tool", label="COMPLETE")
    r = look(sign_in(app, "bob"), "DEAD")
    assert r == {"recorded": True, "agreed": False, "state": "disputed", "effect": None}
    with db() as s:
        assert s.scalar(select(Repo.status)) == "UNKNOWN"
    assert look(sign_in(app, "carol"), "DEAD")["state"] == "disputed"
    out = look(sign_in(app, "dave"), "ABANDONED")
    assert out["state"] == "rejected" and out["effect"] == "applied"
    with db() as s:
        assert s.scalar(select(Repo.status)) == "DEAD"  # the label most used by the winning looks
        assert s.scalar(select(Contribution.state)) == "rejected"


def test_dispute_settled_in_contributors_favour(app, github, db):
    github.add_repo("tiny/tool", gid=1)
    raise_one(sign_in(app, "alice"), "tiny/tool", label="COMPLETE")
    look(sign_in(app, "bob"), "DEAD")
    assert look(sign_in(app, "carol"), "COMPLETE")["state"] == "disputed"
    assert look(sign_in(app, "dave"), "MAINTAINED")["state"] == "confirmed"
    with db() as s:
        assert s.scalar(select(Repo.status)) == "COMPLETE"


def test_existing_verdict_is_not_overwritten(app, db):
    add_pool_repo(db, "pool/repo", gid=9, status="MAINTAINED", classified_by="nim:model")
    raise_one(sign_in(app, "alice"), "pool/repo", label="DEAD")
    out = look(sign_in(app, "bob"), "ABANDONED")
    assert out["state"] == "confirmed" and out["effect"] == "conflict"
    with db() as s:
        repo = s.scalar(select(Repo))
        assert (repo.status, repo.classified_by) == ("MAINTAINED", "nim:model")
    boss = sign_in(app, "boss", maintainer=True)
    conflicts = boss.get("/api/admin/conflicts").json()["conflicts"]
    assert len(conflicts) == 1 and conflicts[0]["community_label"] == "DEAD"
    assert conflicts[0]["verdict"] == "MAINTAINED" and conflicts[0]["verdict_by"] == "nim:model"
    r = boss.post(f"/api/admin/conflicts/{conflicts[0]['id']}", json={"label": "DEAD"})
    assert r.status_code == 200
    with db() as s:
        repo = s.scalar(select(Repo))
        assert (repo.status, repo.classified_by) == ("DEAD", "maintainer")
    assert boss.get("/api/admin/conflicts").json()["conflicts"] == []


def test_existing_verdict_on_the_same_side_just_agrees(app, db):
    add_pool_repo(db, "pool/repo", gid=9, status="MAINTAINED", classified_by="heuristic")
    raise_one(sign_in(app, "alice"), "pool/repo", label="COMPLETE")
    assert look(sign_in(app, "bob"), "COMPLETE")["effect"] == "agrees"
    with db() as s:
        assert s.scalar(select(Repo.status)) == "MAINTAINED"


def test_review_ticket_is_bound_to_the_person(app, github):
    github.add_repo("tiny/tool", gid=1)
    raise_one(sign_in(app, "alice"), "tiny/tool")
    bob, carol = sign_in(app, "bob"), sign_in(app, "carol")
    ticket = bob.get("/api/review/next").json()["item"]["ticket"]
    assert carol.post("/api/review", json={"ticket": ticket, "label": "DEAD"}).json()["error"]["code"] == "bad_ticket"
    assert bob.post("/api/review", json={"ticket": ticket + "x", "label": "DEAD"}).status_code == 400
    assert bob.post("/api/review", json={"ticket": ticket, "label": "UNKNOWN"}).status_code == 400
    assert bob.post("/api/review", json={"ticket": ticket, "label": "DEAD"}).status_code == 200
    assert bob.post("/api/review", json={"ticket": ticket, "label": "DEAD"}).status_code == 409


def test_review_ticket_expires(app, github, clock):
    github.add_repo("tiny/tool", gid=1)
    raise_one(sign_in(app, "alice"), "tiny/tool")
    bob = sign_in(app, "bob")
    ticket = bob.get("/api/review/next").json()["item"]["ticket"]
    clock.advance(hours=3)
    assert bob.post("/api/review", json={"ticket": ticket, "label": "DEAD"}).status_code == 400


def test_skip_passes_over_an_item(app, github):
    github.add_repo("tiny/tool", gid=1)
    raise_one(sign_in(app, "alice"), "tiny/tool")
    bob = sign_in(app, "bob")
    item = bob.get("/api/review/next").json()["item"]
    assert bob.get(f"/api/review/next?skip={item['contribution_id']}").json()["item"] is None
    assert bob.get("/api/review/next?skip=a,b").status_code == 400


def test_low_standing_needs_an_extra_look(app, db, github):
    github.add_repo("tiny/new", gid=50)
    alice = sign_in(app, "alice")
    with db() as s:
        uid = s.scalar(select(User.id).where(User.login == "alice"))
        for i in range(5):
            s.add(Contribution(user_id=uid, full_name=f"old/r{i}", label="DEAD",
                               state="rejected" if i < 3 else "confirmed"))
        s.commit()
    me = alice.get("/api/me").json()
    assert me["standing"]["extra_look"] is True and me["standing"]["agreement_rate"] == 0.4
    assert me["allowance"]["daily_limit"] == 10
    assert raise_one(alice, "tiny/new")["accepted"][0]["looks_needed"] == 2


# ---------------------------------------------------------------------------
# Maintainers
# ---------------------------------------------------------------------------

def test_maintainer_settles_a_dispute(app, github, db):
    github.add_repo("tiny/tool", gid=1)
    raise_one(sign_in(app, "alice"), "tiny/tool", label="COMPLETE")
    look(sign_in(app, "bob"), "DEAD")
    assert sign_in(app, "carol").get("/api/admin/disputes").status_code == 403
    boss = sign_in(app, "boss", maintainer=True)
    disputes = boss.get("/api/admin/disputes").json()["disputes"]
    assert len(disputes) == 1 and disputes[0]["looks"][0]["label"] == "DEAD"
    r = boss.post(f"/api/admin/disputes/{disputes[0]['id']}", json={"label": "MAINTAINED"}).json()
    assert r["state"] == "confirmed" and r["effect"] == "applied"
    with db() as s:
        repo = s.scalar(select(Repo))
        assert (repo.status, repo.classified_by) == ("MAINTAINED", "maintainer")
    assert boss.post(f"/api/admin/disputes/{disputes[0]['id']}", json={"label": "DEAD"}).status_code == 409


def test_maintainer_bans_an_account(app, github, db):
    github.add_repo("tiny/tool", gid=1)
    raise_one(sign_in(app, "spammer"), "tiny/tool")
    boss = sign_in(app, "boss", maintainer=True)
    r = boss.post("/api/admin/users/Spammer/ban", json={"banned": True}).json()
    assert r == {"login": "spammer", "banned": True, "open_labels_rejected": 1}
    assert boss.post("/api/admin/users/boss/ban").status_code == 400
    assert boss.post("/api/admin/users/nobody/ban").status_code == 404
    assert sign_in(app, "carol").get("/api/review/next").json()["item"] is None


# ---------------------------------------------------------------------------
# A person's own data
# ---------------------------------------------------------------------------

def test_export_has_everything(app, github):
    github.add_repo("tiny/tool", gid=1)
    c = sign_in(app, "alice")
    raise_one(c, "tiny/tool", note="mine")
    r = c.get("/api/me/export")
    assert "attachment" in r.headers["content-disposition"]
    data = r.json()
    assert data["account"]["login"] == "alice" and data["contributions"][0]["note"] == "mine"
    assert data["account"]["terms_version"] == "2026-12-05"


def test_delete_account_keeps_labels_anonymised(app, github, db):
    github.add_repo("alice/tool", gid=1)
    github.add_repo("tiny/other", gid=2)
    alice = sign_in(app, "alice")
    raise_one(alice, "alice/tool", note="my baby")
    raise_one(sign_in(app, "bob"), "tiny/other")
    look(alice, "DEAD")
    r = alice.delete("/api/me")
    assert r.status_code == 200 and r.json()["labels_kept_anonymously"] == 1
    assert alice.get("/api/me").json()["signed_in"] is False
    with db() as s:
        u = s.scalar(select(User).where(User.login.like("deleted-%")))
        assert u.github_id < 0 and u.avatar_url is None and u.github_created_at is None
        c = s.scalar(select(Contribution).where(Contribution.user_id == u.id))
        assert c.label == "COMPLETE" and c.note is None and c.is_owner is False and c.looks_needed == 2
        assert s.scalar(select(Review).where(Review.user_id == u.id)) is not None
        assert s.scalars(select(MedalAward).where(MedalAward.user_id == u.id)).all() == []
        assert s.scalar(select(User).where(User.login == "alice")) is None
    # Signing in again brings the same person back to the same row, so the
    # rules still know them (see test_security_account_return.py).
    again = sign_in(app, "alice")
    assert again.get("/api/me").json()["counts"]["raised"] == 1


def test_medals_endpoint(app):
    body = client_for(app).get("/api/medals").json()
    assert [m["at"] for m in body["ladder"]] == [1, 10, 50, 100, 500, 1000]
    assert "confirmed" in body["counts"]


def test_looks_have_a_daily_allowance_too(build, github, clock):
    app = build(contrib_daily_limit=1)
    github.add_repo("tiny/one", gid=1)
    github.add_repo("tiny/two", gid=2)
    raise_one(sign_in(app, "alice"), "tiny/one")
    raise_one(sign_in(app, "carol"), "tiny/two")
    bob = sign_in(app, "bob")
    look(bob, "COMPLETE")
    r = bob.get("/api/review/next")
    assert r.status_code == 429 and r.json()["error"]["code"] == "daily_limit"
    assert r.headers["retry-after"] == str(12 * 3600)  # the clock is at noon UTC
    clock.advance(hours=12)
    assert bob.get("/api/review/next").json()["item"] is not None
