"""Spot repositories that are not a software project at all.

The Archivist's five statuses ask "is this project alive?". That question
assumes there is a project. A share of what GitHub search returns is something
else: a bot-updated list of proxies, a profile page, a personal blog, an empty
shell. In December 2026 an audit of the 1,761 repos then labelled eligible
found that about one in ten was one of these, all judged "maintained" because
they had been pushed recently.

Nothing here decides a verdict. A finding does two things:

- ``necromancer repair-kinds`` withdraws an old, unverified "eligible" label
  from a repo that has a finding, so it leaves the site until it has been
  read again;
- the finding can be shown to the Archivist as a note, so the model starts
  from the right question.

Every rule needs two independent signals, or one that is a plain fact (a
``.github.io`` name). One keyword alone is never enough: "playlist" matches a
music downloader and "proxy" matches a reverse proxy. Each rule was read
against every repo it matched in the eligible pool before it was kept; the
ones that could not be made clean (size alone, repeated topic prefixes) were
dropped. The numbers are in docs/DECISIONS.md.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from necromancer.utils.readme_stats import link_line_count

_FLAGS = re.I | re.S


def _words(*alternatives: str) -> re.Pattern:
    """Match any alternative as a whole word (ASCII word boundaries, so it also works next to CJK text)."""
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(alternatives) + r")(?![a-z0-9])", _FLAGS)


@dataclass(frozen=True)
class KindFinding:
    kind: str        # short machine name, for example "data_feed"
    label: str       # plain words for people and for the prompt
    evidence: str    # what was matched


#: Kind names and the plain label each one carries.
KINDS: dict[str, str] = {
    "deception_tool": "a tool whose stated purpose is to deceive or steal",
    "search_bait": "a repository dressed up to be found by search, not a project",
    "data_feed": "a list that a script refreshes on a schedule, not software",
    "data_dump": "a bulk store of list files, not software",
    "profile_page": "a GitHub profile page",
    "site_source": "the source of a website, not a tool",
    "personal_setup": "one person's machine configuration",
    "link_catalogue": "a catalogue of links to other projects",
    "practice_repo": "a practice repository for first contributions",
    "bulk_store": "a large store of files with almost nothing written about it",
    "nothing_to_read": "too little written down to judge",
}

# --- A list that a bot keeps fresh -----------------------------------------

#: Lists of network endpoints. These words name the list itself, so a large
#: repository carrying one is a dump (see ``DUMP_SIZE_KB``).
_DUMP_NOUNS = (
    r"iptv", r"m3u8?", r"tvbox",
    r"v2ray", r"vless", r"vmess",
    r"free[- ]?(?:nodes?|prox(?:y|ies)|v2ray|vpn|configs?|subscriptions?)",
    r"prox(?:y|ies)[- ]?lists?", r"public prox(?:y|ies)", r"subscription links?",
    r"block[- ]?lists?", r"black[- ]?lists?", r"ip[- ]?lists?",
)
_DUMP_NOUN = _words(*_DUMP_NOUNS)
_DUMP_NOUN_CJK = re.compile(r"免费节点|公开节点|节点订阅|节点信息|订阅链接|订阅合集|订阅汇总|免费订阅|代理列表|直播源")

#: Everything a schedule might be refreshing. Wider than the dump nouns, and
#: deliberately without bare "proxy", "playlist", "config", "feed" or "订阅"
#: (subscription): those are everyday words in real software.
_FEED_NOUN = _words(
    *_DUMP_NOUNS,
    r"shadowsocks", r"clash", r"sing-?box", r"mihomo",
    r"filter[- ]?lists?", r"hosts? files?",
    r"threat[- ]?(?:intel(?:ligence)?|feeds?)", r"iocs?",
    r"disposable[- ]email", r"leaderboard", r"trending",
)
_FEED_NOUN_CJK = re.compile(_DUMP_NOUN_CJK.pattern + r"|规则列表|规则集|黑名单|热点|热榜|风云榜")
#: A repository whose name ends in "list", "lists" or "feeds".
_LIST_NAME = re.compile(r"(?:^|[-_. ])(?:lists?|feeds)$", re.I)

#: A statement that a schedule, not a person, produces the content.
_FEED_SCHEDULE = re.compile(
    r"(?<![a-z])(?:"
    r"auto[- ]?(?:matically )?(?:updat|refresh|generat|fetch|collect|scrap|aggregat|sync)\w*"
    r"|(?:updat|refresh|generat|fetch|scrap|collect)\w*\s+(?:automatically|every|each|hourly|daily|nightly)"
    r"|(?:hourly|daily|nightly)[- ](?:updat|refresh)\w*"
    r"|every \d+ ?(?:m|min|mins|minutes?|h|hrs?|hours?)(?![a-z])"
    r"|(?:updated|refreshed) (?:hourly|daily|every)"
    r"|by github actions"
    r")|每\s*\d*\s*(?:分钟|小时|天|日)|每[天日]\s*(?:自动)?更新|定时(?:更新|爬取|抓取)|自动(?:更新|聚合|抓取|爬取|采集)|持续更新"
    r"|автоматически (?:генерируем|обновля|собира)\w*|обновля\w+ (?:ежедневно|каждый|каждые|раз в)",
    _FLAGS,
)

#: A repository this large that carries a list of endpoints is the list,
#: unless it says it is a program: VPN installers and config testers are large
#: too, because they ship binaries.
DUMP_SIZE_KB = 100 * 1024
_PROGRAM_WORD = _words(r"tester", r"client", r"installer", r"plugin", r"extension", r"gui", r"cli", r"library", r"sdk",
                       r"app", r"panel")

# --- Bait: a repository dressed up to be found by search --------------------

#: Search bait opens its name with a product word, repeats that word across
#: its topics ("dlss5-amd", "dlss5-any-gpu", ...) and adds the year. Real
#: projects repeat a prefix too (leaflet-*, sass-*), so the count alone was
#: not clean; all three conditions together were, on the three repos they hit.
BAIT_TOPIC_REPEATS = 6
_YEAR_TOPIC = re.compile(r"-20\d\d$")

# --- A person's page rather than a project ---------------------------------

_PROFILE_MARKERS = re.compile(
    r"github-readme-stats|github-profile|readme-typing-svg|komarev\.com/ghpvc|profile[- ]readme|"
    r"\bhi(?: there)?,? i(?:'|’)?m\b|\babout me\b|\bmy (?:skills|tech stack|journey)\b|"
    r"contribution (?:graph|skyline|snake)|sobre mim|apresenta[cç][aã]o pessoal",
    _FLAGS,
)
_SITE_NAME = re.compile(r"\.github\.(?:io|com)$", re.I)
_SITE_WORD_NAME = re.compile(r"^(?:website|web-?site|site|blog|homepage|www|landing-?page|portfolio)$", re.I)
_SITE_TOPIC = re.compile(r"(?<![a-z0-9-])(?:personal|church|company|portfolio|my)-(?:website|site|blog)(?![a-z0-9-])", re.I)
_PERSONAL_SITE = re.compile(
    r"\bmy (?:personal )?(?:blog|website|web site|homepage|site|portfolio)\b|"
    r"\bmy personal (?:homepage|site|blog|website)\b|"
    r"\bblog (?:with|built with|powered by|using) (?:github pages|jekyll|hugo|hexo|gatsby|astro)\b|"
    r"^(?:the )?(?:[\w.-]+(?:'s|’s)?|[\w.-]+ (?:official|public)) (?:blog|website)\.?$",
    _FLAGS,
)
_SETUP_NAME = re.compile(r"^(?:\.?dotfiles?|dot-?files|\.?config|nixos-config|nix-config|nixfiles|dots)$", re.I)
_SETUP_TEXT = re.compile(
    r"\bpersonal (?:infrastructure|infra|dotfiles|machine setup|nix(?:os)? config\w*)\b|"
    r"\bmy (?:dotfiles|nix(?:os)? config\w*|(?:neo)?vim config\w*|nvim config\w*|emacs config\w*|machine setup)\b",
    _FLAGS,
)

# --- Lists of other people's work, and practice grounds --------------------

_AWESOME_NAME = re.compile(r"^awesome[-_]", re.I)
_CATALOGUE_WORDS = re.compile(r"\b(?:curated|catalogu?e|lists?|collection of|resources)\b", _FLAGS)
#: Link lines in the README that count as the second signal for a catalogue.
CATALOGUE_LINK_LINES = 20

_PRACTICE = re.compile(
    r"\bfirst[- ]contributions?\b|\bnever contributed\b|\bfirst (?:open[- ]source )?pull request\b|"
    r"\bpractice (?:making|your first)\b",
    _FLAGS,
)

# --- Nothing to read -------------------------------------------------------

EMPTY_README_CHARS = 120
EMPTY_DESCRIPTION_CHARS = 20
#: A repository over ``BULK_SIZE_KB`` whose README is under this is a store of files.
BULK_README_CHARS = 200
BULK_SIZE_KB = 100 * 1024

# --- Tools whose stated purpose is to deceive or steal ----------------------

_DECEPTION = _words(
    r"fake[- ](?:balance|transactions?|wallets?|receipts?|payments?|usdt|btc)",
    r"balance[- ]spoof\w*", r"(?:wallet|crypto|seed|password|cookie|token|discord)[- ]?(?:stealer|drainer|grabber)",
    r"stealers?", r"drainers?", r"flash[- ]usdt", r"usdt[- ]flash\w*", r"seed[- ]?phrase[- ](?:finder|cracker|brute\w*)",
    r"keygens?", r"license[- ](?:bypass|crack\w*)", r"account[- ]cracker",
)


def _topics_text(topics) -> str:
    if not topics:
        return ""
    if isinstance(topics, (list, tuple)):
        return " ".join(map(str, topics))
    return re.sub(r'[\[\]",]', " ", str(topics))


def _topic_list(topics) -> list[str]:
    if not topics:
        return []
    if isinstance(topics, (list, tuple)):
        return [str(t) for t in topics if t]
    return [t for t in re.split(r'[\[\]",\s]+', str(topics)) if t]


def _bait_topics(topics, name: str) -> str | None:
    """Evidence text when the topics repeat the repo's own first word many times and carry a year stamp."""
    names = _topic_list(topics)
    stamped = [t for t in names if _YEAR_TOPIC.search(t)]
    if not stamped:
        return None
    counts: dict[str, int] = {}
    for t in names:
        first = t.split("-")[0].lower()
        counts[first] = counts.get(first, 0) + 1
    word, n = max(counts.items(), key=lambda kv: kv[1])
    if n < BAIT_TOPIC_REPEATS or not name.lower().startswith(word):
        return None
    return f'{n} topics begin with "{word}", one of them "{stamped[0]}"'


def _found(kind: str, evidence: str) -> KindFinding:
    return KindFinding(kind, KINDS[kind], evidence)


def _mb(size_kb: int) -> str:
    return f"{size_kb // 1024:,} MB"


def find_kind(full_name: str | None, description: str | None, topics, readme: str | None,
              size_kb: int | None = None) -> KindFinding | None:
    """The first finding that applies, or None when this looks like an ordinary project."""
    full_name = full_name or ""
    owner, _, name = full_name.partition("/")
    description = " ".join((description or "").split())
    topic_text = _topics_text(topics)
    readme = readme or ""
    readme_len = len(readme.strip())
    head = readme[:1500]
    spaced_name = re.sub(r"[-_.]+", " ", name)
    about = f"{spaced_name} | {description} | {topic_text}"
    said = f"{description} | {topic_text}"
    size_kb = size_kb or 0

    # 1. Stated purpose is fraud or theft. Checked first: it must never be shown.
    m = _DECEPTION.search(about)
    if m:
        return _found("deception_tool", f'"{m.group(0)}" in the name, description or topics')

    bait = _bait_topics(topics, name)
    if bait:
        return _found("search_bait", bait)

    # 2. A list that a schedule keeps fresh: what it lists AND that a bot refreshes it.
    noun = _FEED_NOUN.search(about) or _FEED_NOUN_CJK.search(about) or _LIST_NAME.search(name)
    if noun:
        sched = _FEED_SCHEDULE.search(said) or _FEED_SCHEDULE.search(head)
        if sched:
            return _found("data_feed", f'"{noun.group(0).strip(" -_.")}" with "{" ".join(sched.group(0).split())}"')

    # 3. A list of endpoints in a repository too large to be anything but the list.
    dump = _DUMP_NOUN.search(about) or _DUMP_NOUN_CJK.search(about) or _DUMP_NOUN_CJK.search(readme[:300])
    if dump and size_kb >= DUMP_SIZE_KB and not _PROGRAM_WORD.search(description):
        return _found("data_dump", f'"{dump.group(0)}" in a repository of {_mb(size_kb)}')

    # 4. A profile page: the repo is named after its owner and reads like a self-introduction.
    if owner and name.lower() == owner.lower():
        m = _PROFILE_MARKERS.search(f"{said} | {head}")
        if m:
            return _found("profile_page", f'named after its owner, with "{m.group(0)}"')

    # 5. A website's source: a blog, a personal site or an organisation's site.
    if _SITE_NAME.search(name) or _SITE_WORD_NAME.match(name):
        return _found("site_source", f'the repository is named "{name}"')
    m = _PERSONAL_SITE.search(description) or _SITE_TOPIC.search(topic_text)
    if m:
        return _found("site_source", f'"{m.group(0)}" in the description or topics')

    # 6. One person's machine setup.
    if _SETUP_NAME.match(name):
        return _found("personal_setup", f'the repository is named "{name}"')
    m = _SETUP_TEXT.search(description) or _SETUP_TEXT.search(readme[:300])
    if m:
        return _found("personal_setup", f'"{m.group(0)}" in the description or the top of the README')

    # 7. A catalogue of links: an "awesome" name AND list words or a README made of links.
    if _AWESOME_NAME.match(name):
        links = link_line_count(readme)
        m = _CATALOGUE_WORDS.search(f"{said} | {readme[:600]}")
        if m or links >= CATALOGUE_LINK_LINES:
            why = f'"{m.group(0)}"' if m else f"{links} link lines in the README"
            return _found("link_catalogue", f'named "{name}", with {why}')

    # 8. A practice ground for first pull requests.
    m = _PRACTICE.search(said)
    if m:
        return _found("practice_repo", f'"{m.group(0)}" in the description or topics')

    # 9. Large, with next to nothing written about it. A README that was never
    #    stored does not count: the fetcher misses some (README.rst, docs/README).
    if size_kb >= BULK_SIZE_KB and readme and readme_len < BULK_README_CHARS:
        return _found("bulk_store", f"{_mb(size_kb)} with a README of {readme_len} characters")

    # 10. Nothing to read: no README to speak of, no real description, no topics.
    if readme_len < EMPTY_README_CHARS and len(description) < EMPTY_DESCRIPTION_CHARS and not topic_text.strip():
        return _found("nothing_to_read",
                      f"README of {readme_len} characters, description of {len(description)}, no topics")

    return None


def find_kind_for(repo) -> KindFinding | None:
    """``find_kind`` for a Repo row."""
    return find_kind(repo.full_name, repo.description, repo.topics, repo.readme, getattr(repo, "size_kb", None))


def too_little_to_judge(repo) -> KindFinding | None:
    """The "nothing to read" finding, but only for a README we actually stored (decision 26).

    Such a repo is not sent to a model: with a few lines of README, no real
    description and no topics, any status a model gives is a guess, and a person
    reading the same lines learns no more. A README that was never stored does
    not count: the fetcher misses some (README.rst, docs/README), and None means
    "not fetched", never "empty". Those repos go to the model as before.
    """
    if not repo.readme:
        return None
    finding = find_kind_for(repo)
    return finding if finding is not None and finding.kind == "nothing_to_read" else None
