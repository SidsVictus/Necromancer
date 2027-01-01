"""Public shape, site data files, RSS and sitemap."""
import json
from datetime import date, datetime
from xml.etree import ElementTree as ET

import pytest

from necromancer.db.models import Domain, Repo, RepoStatus
from necromancer.export import shape
from necromancer.export.site import build_site, js_literal, write_site
from necromancer.export.text import plain_sentence, prose_paragraphs
from necromancer.resurfacing.picks import build_range

TODAY = date(2027, 3, 3)
CONTRACT_KEYS = {"id", "full_name", "owner", "name", "url", "description", "epitaph", "excerpt", "language", "stars",
                 "license", "size_kb", "topics", "created", "last_push", "status", "domain", "keywords"}

README = """<p align="center"><img src="logo.png"></p>

# Tidy

[![CI](https://github.com/o/tidy/actions/workflows/ci.yml/badge.svg)](https://github.com/o/tidy/actions)
[![PyPI](https://img.shields.io/pypi/v/tidy)](https://pypi.org/project/tidy)

Tidy reads **messy** CSV files and writes [clean tables](https://example.com/docs) that other tools can load.
It guesses the delimiter and the header row for you.

## Install

```
pip install tidy
```
"""


def add(session, i, *, status=RepoStatus.MAINTAINED, domain_id=None, **kw):
    base = dict(
        github_id=i, full_name=f"Owner{i}/Some.Repo_{i}", description=f"🚀 A tool number {i} that tidies data files...",
        stars=40 + i, language=["Python", "Go", "Rust"][i % 3], status=status, archived=False,
        topics=json.dumps(["csv", "data-cleaning", "tables", "etl", "x1", "x2", "x3", "x4", "x5"]),
        license="MIT", size_kb=120, readme=README, pushed_at=datetime(2026, 9, 12, 8, 30),
        created_at=datetime(2020, 5, 1), quality_score=0.5 + (i % 10) / 20, domain_id=domain_id,
    )
    base.update(kw)
    r = Repo(**base)
    session.add(r)
    return r


@pytest.fixture
def corpus(tmp_db):
    doms = [Domain(cluster_id=i, name=n, slug=s, blurb=f"About {n}.", keywords='["a", "b"]')
            for i, (n, s) in enumerate([("Data tools", "data"), ("Networks", "net"), ("Empty", "empty")])]
    tmp_db.add_all(doms)
    tmp_db.commit()
    for i in range(1, 41):
        add(tmp_db, i, domain_id=doms[i % 2].id if i % 5 else None)
    for i in range(100, 110):
        add(tmp_db, i, status=RepoStatus.UNKNOWN, domain_id=doms[2].id)
    add(tmp_db, 200, status=RepoStatus.DEAD)
    tmp_db.commit()
    return tmp_db


def test_repo_slug():
    assert shape.repo_slug("mpmath/mpmath") == "mpmath-mpmath"
    assert shape.repo_slug("lydell/json-stringify-pretty-compact") == "lydell-json-stringify-pretty-compact"
    assert shape.repo_slug("DCjanus/cang.jie__x") == "dcjanus-cang-jie-x"


def test_public_repo_matches_contract(corpus):
    r = corpus.query(Repo).filter_by(github_id=3).one()
    p = shape.public_repo(r)
    assert set(p) == CONTRACT_KEYS
    assert p["id"] == "owner3-some-repo-3"
    assert p["owner"] == "Owner3" and p["name"] == "Some.Repo_3"
    assert p["url"] == "https://github.com/Owner3/Some.Repo_3"
    assert p["created"] == "2020-05-01" and p["last_push"] == "2026-09-12"
    assert p["status"] == "MAINTAINED" and p["domain"] == "net"
    assert len(p["topics"]) == 8
    assert 0 < len(p["keywords"]) <= 14 and all(k == k.lower() for k in p["keywords"])
    assert len(p["excerpt"]) <= 320
    json.dumps(p)  # plain data only


def test_epitaph_cleans_description_and_prefers_summary(corpus):
    r = corpus.query(Repo).filter_by(github_id=3).one()
    assert shape.epitaph(r) == "A tool number 3 that tidies data files."
    r.summary = "Cleans up CSV files so other tools can read them"
    assert shape.epitaph(r) == "Cleans up CSV files so other tools can read them."


def test_epitaph_falls_back_to_readme_words_never_invents(corpus):
    r = corpus.query(Repo).filter_by(github_id=3).one()
    r.description = None
    assert shape.epitaph(r).startswith("Tidy reads messy CSV files")
    r.readme = None
    assert shape.epitaph(r) == ""


def test_plain_sentence():
    assert plain_sentence("fastgrab - a fast screenshot tool :zap: ✨...", name="fastgrab") == "A fast screenshot tool."
    assert plain_sentence("[![x](b.svg)](l) Parses YAML files quickly. Also does JSON.") == "Parses YAML files quickly."
    assert plain_sentence(None) == ""


def test_excerpt_is_first_real_prose(corpus):
    r = corpus.query(Repo).filter_by(github_id=3).one()
    assert shape.excerpt(r) == ("Tidy reads messy CSV files and writes clean tables that other tools can load. "
                                "It guesses the delimiter and the header row for you.")
    assert prose_paragraphs("# Title\n\n[![b](x)](y)\n\n- a list item that is long enough to count\n") == []


def test_curated_overrides_are_used(tmp_db):
    r = add(tmp_db, 1, full_name="mpmath/mpmath", description="Python library for arbitrary-precision floating-point arithmetic")
    tmp_db.commit()
    p = shape.public_repo(r)
    assert p["epitaph"] == "Does floating-point arithmetic to arbitrary precision in Python."
    assert "bignum" in p["keywords"]


def test_service_functions(corpus):
    assert shape.get_repo("owner3/some.repo_3", session=corpus)["id"] == "owner3-some-repo-3"
    assert shape.get_repo("nobody/nothing", session=corpus) is None
    doms = shape.list_domains(session=corpus)
    assert [d["id"] for d in doms] == ["data", "net"] or [d["id"] for d in doms] == ["net", "data"]
    assert all(set(d) == {"id", "name", "blurb", "count", "keywords"} for d in doms)
    assert "empty" not in [d["id"] for d in doms]  # no eligible repos in it
    repos, total = shape.domain_repos("net", limit=5, session=corpus)
    assert total == sum(1 for i in range(1, 41) if i % 5 and i % 2 == 1) and len(repos) == 5
    scores = [corpus.query(Repo).filter_by(full_name=r["full_name"]).one().quality_score for r in repos]
    assert scores == sorted(scores, reverse=True)
    assert shape.domain_repos("nope", session=corpus) == ([], 0)
    assert shape.get_feed(TODAY, session=corpus) is None
    build_range(corpus, TODAY, 2)
    feed = shape.get_feed(TODAY + (date(2027, 3, 10) - TODAY), session=corpus)  # a week later: newest earlier day
    assert feed["date"] == "2027-03-04"
    assert set(feed["lead"]) == CONTRACT_KEYS and len(feed["picks"]) == 5
    assert set(feed["byDomain"]) == {"data", "net"}


def test_stats_shape(corpus):
    s = shape.get_stats(session=corpus)
    assert s["exhumed"] == 51 and s["awaiting"] == 10 and s["judged"] == 41
    assert s["languages"] == 3 and sum(x["count"] for x in s["byLanguage"]) == 51
    ids = [v["id"] for v in s["byVerdict"]]
    assert ids[:2] == ["maintained", "complete"] and "dead" in ids and ids[-1] == "awaiting"
    assert all({"name", "count"} <= set(x) for x in s["byStratum"])
    assert sum(x["count"] for x in s["byStratum"]) == 51


def test_site_data_shape(corpus):
    build_range(corpus, TODAY - date.resolution * 2, 5)
    site = build_site(corpus, TODAY)
    d = site["data"]
    assert set(d) == {"generated", "source", "domains", "repos", "feed", "suggestions", "ledger"}
    assert d["source"] == "corpus"
    f = d["feed"]
    assert f["date"] == TODAY.isoformat()
    assert f["lead"] and len(f["picks"]) == 5
    assert set(f["schedule"]) == {(TODAY + date.resolution * k).isoformat() for k in range(-2, 3)}
    assert f["schedule"][TODAY.isoformat()] == {"lead": f["lead"], "picks": f["picks"]}
    ids = {r["id"] for r in d["repos"]}
    referenced = {f["lead"], *f["picks"]} | {i for v in f["byDomain"].values() for i in v}
    referenced |= {i for e in f["schedule"].values() for i in [e["lead"], *e["picks"]]}
    assert referenced == ids  # every card the site needs, and nothing else
    assert all(len(v) <= 6 for v in f["byDomain"].values())
    pool = site["pool"]["repos"]
    assert len(pool) == 40 and all(r["status"] in ("MAINTAINED", "COMPLETE") for r in pool)
    assert all(set(r) == CONTRACT_KEYS for r in pool)
    assert 1 <= len(d["suggestions"]) <= 8


def test_site_works_with_no_domains(tmp_db):
    for i in range(1, 9):
        add(tmp_db, i)
    tmp_db.commit()
    build_range(tmp_db, TODAY, 1)
    d = build_site(tmp_db, TODAY)["data"]
    assert d["domains"] == [] and d["feed"]["byDomain"] == {}
    assert len(d["repos"]) == 6


def test_site_with_no_picks_yet(tmp_db):
    add(tmp_db, 1)
    tmp_db.commit()
    d = build_site(tmp_db, TODAY)["data"]
    assert d["feed"]["lead"] is None and d["feed"]["picks"] == [] and d["feed"]["schedule"] == {}


def test_terminal_answers_ship_in_repos_js(tmp_db):
    add(tmp_db, 1, full_name="jelmer/silver-platter")
    add(tmp_db, 2, full_name="palantir/go-githubapp", status=RepoStatus.DEAD)
    add(tmp_db, 3)
    tmp_db.commit()
    names = {r["full_name"] for r in build_site(tmp_db, TODAY)["data"]["repos"]}
    assert names == {"jelmer/silver-platter"}  # not eligible, not a terminal answer: left to pool.js


def test_js_literal_is_script_safe_json():
    text = js_literal({"a": "</script><!-- x  "})
    assert "</" not in text and "<!--" not in text and " " not in text
    assert json.loads(text) == {"a": "</script><!-- x  "}


def test_written_files_parse(corpus, tmp_path):
    build_range(corpus, TODAY, 3)
    corpus.query(Repo).filter_by(github_id=1).one().description = "Breaks out </script> of tags"
    corpus.commit()
    sizes = write_site(corpus, tmp_path, TODAY)
    assert len(sizes) == 4 and all(n > 0 for n in sizes.values())
    for name, var in (("repos.js", "NECRO_DATA"), ("pool.js", "NECRO_POOL")):
        text = (tmp_path / "data" / name).read_text(encoding="utf-8")
        assert "</script" not in text.lower()
        body = text.split(f"window.{var} = ", 1)[1].rstrip().rstrip(";")
        assert isinstance(json.loads(body), dict)
    assert not list(tmp_path.rglob("*.tmp"))


def test_rss_is_valid_and_hides_future_days(corpus, tmp_path):
    build_range(corpus, TODAY - date.resolution, 4)
    write_site(corpus, tmp_path, TODAY)
    root = ET.parse(tmp_path / "feed.xml").getroot()
    assert root.tag == "rss" and root.get("version") == "2.0"
    items = root.findall("./channel/item")
    assert len(items) == 12  # yesterday and today; the two future days stay hidden
    for it in items:
        assert it.findtext("title") and it.findtext("link").startswith("https://github.com/")
        assert it.findtext("guid") and it.findtext("pubDate")
    smap = ET.parse(tmp_path / "sitemap.xml").getroot()
    assert smap.tag.endswith("urlset") and smap.find("{http://www.sitemaps.org/schemas/sitemap/0.9}url") is not None
