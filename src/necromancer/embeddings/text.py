"""Turn a repo's raw text into what the embedding model and the keyword index read.

all-MiniLM-L6-v2 reads about 256 word pieces and drops the rest, and the top
of a typical README is logos, badges, HTML and links. So we strip the markup,
skip the boilerplate sections (install, licence, contributing, ...), and put
the meaningful parts first: name, description, topics, the LLM summary, then
the first real prose of the README.
"""
from __future__ import annotations

import html
import json
import re
import unicodedata
from dataclasses import dataclass

# --- Patterns --------------------------------------------------------------

_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
_HTML_DROP_BLOCK = re.compile(
    r"<(script|style|svg|picture|video|audio|pre|table|object|iframe)\b.*?</\1\s*>", re.S | re.I
)
_HTML_HEADING = re.compile(r"<h([1-6])\b[^>]*>(.*?)</h\1\s*>", re.S | re.I)
_HTML_VOID_MEDIA = re.compile(r"<(img|source|video|br|hr|input|meta|link)\b[^>]*/?>", re.I)
_HTML_BLOCK_END = re.compile(r"</(p|div|li|ul|ol|blockquote|section|details|summary|tr|dd|dt)\s*>", re.I)
_HTML_TAG = re.compile(r"</?[a-zA-Z][a-zA-Z0-9-]*\b[^>]*>")

# [![alt](img)](link) and [![alt][ref]][ref]: badges wrapped in links.
_MD_LINKED_IMAGE = re.compile(r"\[\s*!\[[^\]]*\](?:\([^)]*\)|\[[^\]]*\])\s*\](?:\([^)]*\)|\[[^\]]*\])?")
_MD_IMAGE = re.compile(r"!\[[^\]]*\](?:\([^)]*\)|\[[^\]]*\])")
_MD_LINK_DEF = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*\S+.*$", re.M)
_MD_TOC_LINE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s*\[[^\]]*\]\(#[^)]*\)\s*$")
_MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_MD_REF_LINK = re.compile(r"\[([^\]]+)\]\[[^\]]*\]")
_AUTOLINK = re.compile(r"<(?:https?|ftp|mailto):[^>]*>", re.I)
_BARE_URL = re.compile(r"\b(?:https?://|www\.)\S+", re.I)
_INLINE_CODE = re.compile(r"`+([^`]*)`+")
_BOLD = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1")
_ITALIC = re.compile(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])")
_EMOJI_CODE = re.compile(r":[a-z0-9_+-]{2,30}:")
_GH_ALERT = re.compile(r"\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]", re.I)
_HR = re.compile(r"^\s*([-*_=])(\s*\1){2,}\s*$")
_ATX_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*)$")
_FENCE_OPEN = re.compile(r"^\s*(`{3,}|~{3,})")
_WORD = re.compile(r"[A-Za-z][A-Za-z'’-]*")
_SPACE = re.compile(r"[ \t ]+")

#: Section headings whose content is boilerplate, not a description.
_SKIP_SECTION = re.compile(
    r"^(table of contents|contents|toc|index|install(ation|ing)?|getting started|quick ?start|setup|set up|"
    r"requirements|prerequisites|dependencies|build(ing)?( from source)?|compil(e|ing)|"
    r"licen[cs]e|copyright|contribut(e|ing|ors?|ion)|code of conduct|authors?|maintainers?|credits|"
    r"acknowledg(e)?ments?|thanks|sponsors?|backers|supporters|donat(e|ions?)|funding|support( us)?|"
    r"star history|stargazers|changelog|change log|release notes|history|roadmap|todo|"
    r"badges|status|community|contact|faq|security|disclaimer|citation|cite|citing|"
    r"development|testing|tests|running tests|deploy(ment)?|docker|configuration|"
    r"star|show your support|related( projects)?|see also|links|resources)\b"
)

_TOC_HEADING = re.compile(r"^(table of contents|contents|toc|index)\b")

#: Paragraphs that start like this are commands or code, not prose.
_CODE_START = re.compile(
    r"^(\$|>>>|#!|npm |npx |pnpm |yarn |pip3? |pipx |uv |cargo |go (get|install|run) |brew |apt(-get)? |"
    r"docker |git clone|curl |wget |import |from \S+ import|const |let |var |use |fn |func |def |class |"
    r"#include|package |require\(|export |sudo )",
    re.I,
)

#: Sentences that are about the README or the project's admin, not about what it does.
_FLUFF = re.compile(
    r"^(made with|built with love|licensed under|copyright|if you (like|find|enjoy)|please (star|consider)|"
    r"give (it|us) a star|star (this|the) (repo|project)|this (project|repo(sitory)?) (is|was) (licensed|bootstrapped)|"
    r"see (the )?(docs|documentation)|documentation (is|can be)|read the docs|for more information|"
    r"(click|visit) )",
    re.I,
)

_TOPIC_SPLIT = re.compile(r"[-_]+")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


@dataclass
class Block:
    kind: str      # "heading", "para" or "item"
    text: str
    level: int = 0  # heading level
    skipped: bool = False  # inside a boilerplate section


# --- Small helpers ---------------------------------------------------------

def parse_topics(raw) -> list[str]:
    """Topics come from the database as a JSON array string (or None)."""
    if not raw:
        return []
    if isinstance(raw, (list, tuple)):
        return [str(t) for t in raw if t]
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return [t.strip() for t in str(raw).split(",") if t.strip()]
    return [str(t) for t in value if t] if isinstance(value, list) else []


def humanize_name(full_name: str | None) -> str:
    """'gajus/eslint-plugin-jsdoc' -> 'eslint plugin jsdoc'; 'FastAPI' stays readable."""
    if not full_name:
        return ""
    name = full_name.rsplit("/", 1)[-1]
    name = _CAMEL.sub(" ", name)
    name = re.sub(r"[-_.]+", " ", name)
    return _SPACE.sub(" ", name).strip()


def _strip_symbols(text: str) -> str:
    # Emoji and pictographs carry nothing the model can use.
    return "".join(
        ch for ch in text if ch != "�" and unicodedata.category(ch) not in ("So", "Cs", "Co")
    )


def clean_inline(text: str | None) -> str:
    """Markup-free single-line text: for descriptions, summaries and README lines."""
    if not text:
        return ""
    t = _HTML_COMMENT.sub(" ", text)
    t = _MD_LINKED_IMAGE.sub(" ", t)
    t = _MD_IMAGE.sub(" ", t)
    t = _HTML_VOID_MEDIA.sub(" ", t)
    t = _HTML_TAG.sub(" ", t)
    t = _MD_LINK.sub(r"\1", t)
    t = _MD_REF_LINK.sub(r"\1", t)
    t = _AUTOLINK.sub(" ", t)
    t = _BARE_URL.sub(" ", t)
    t = _INLINE_CODE.sub(r"\1", t)
    t = _BOLD.sub(r"\2", t)
    t = _ITALIC.sub(r"\1", t)
    t = _EMOJI_CODE.sub(" ", t)
    t = _GH_ALERT.sub(" ", t)
    t = html.unescape(t)
    t = _strip_symbols(t)
    t = _SPACE.sub(" ", t.replace("\n", " "))
    return t.strip(" -|:")


def _remove_fences(lines: list[str]) -> list[str]:
    out: list[str] = []
    fence: str | None = None
    for line in lines:
        m = _FENCE_OPEN.match(line)
        if fence is None:
            if m:
                fence = m.group(1)[0] * 3
                out.append("")
                continue
            out.append(line)
        elif line.strip().startswith(fence):
            fence = None
    return out


def _is_table_line(line: str) -> bool:
    s = line.strip()
    return s.startswith("|") or s.count("|") >= 2 or bool(re.match(r"^:?-{3,}:?(\s*\|\s*:?-{3,}:?)+$", s))


# --- README parsing --------------------------------------------------------

def readme_blocks(md: str | None) -> list[Block]:
    """Split a README into clean headings, paragraphs and list items."""
    if not md:
        return []
    t = md.replace("\r\n", "\n").replace("\r", "\n")
    t = _HTML_COMMENT.sub("\n", t)
    lines = _remove_fences(t.split("\n"))
    t = "\n".join(lines)
    t = _HTML_DROP_BLOCK.sub("\n", t)
    t = _HTML_HEADING.sub(lambda m: "\n" + "#" * int(m.group(1)) + " " + _HTML_TAG.sub(" ", m.group(2)) + "\n", t)
    t = re.sub(r"<br\s*/?>", "\n", t, flags=re.I)
    t = _HTML_BLOCK_END.sub("\n\n", t)
    t = re.sub(r"<(p|div|ul|ol|blockquote|section|details|summary)\b[^>]*>", "\n\n", t, flags=re.I)
    t = _MD_LINK_DEF.sub("", t)

    blocks: list[Block] = []
    para: list[str] = []

    def flush() -> None:
        if para:
            text = clean_inline(" ".join(p.rstrip("\\").rstrip() for p in para))
            if text:
                blocks.append(Block("para", text))
            para.clear()

    lines = t.split("\n")
    i = 0
    while i < len(lines):
        raw = lines[i]
        line = raw.rstrip()
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        stripped = line.strip()
        if not stripped or _HR.match(stripped) and not para:
            flush()
            i += 1
            continue
        if _MD_TOC_LINE.match(line) or _is_table_line(line):
            flush()
            i += 1
            continue
        if raw.startswith("    ") and not para and not _LIST_ITEM.match(line):
            i += 1  # indented code block
            continue
        h = _ATX_HEADING.match(line)
        if h:
            flush()
            text = clean_inline(h.group(2))
            if text:
                blocks.append(Block("heading", text, level=len(h.group(1))))
            i += 1
            continue
        if para == [] and nxt and re.match(r"^(=+|-+)$", nxt) and not _LIST_ITEM.match(line):
            text = clean_inline(stripped)
            if text:
                blocks.append(Block("heading", text, level=1 if nxt[0] == "=" else 2))
            i += 2
            continue
        stripped = stripped.lstrip("> ").strip() if stripped.startswith(">") else stripped
        li = _LIST_ITEM.match(stripped)
        if li:
            flush()
            text = clean_inline(li.group(1))
            if text:
                blocks.append(Block("item", text))
            i += 1
            continue
        para.append(stripped)
        i += 1
    flush()

    # Mark boilerplate sections.
    skip_level: int | None = None
    in_toc = False
    for b in blocks:
        if b.kind == "heading":
            if skip_level is not None and b.level <= skip_level:
                skip_level = None
            in_toc = False
            key = re.sub(r"[^a-z ]+", " ", b.text.lower()).strip()
            key = _SPACE.sub(" ", key)
            if _SKIP_SECTION.match(key):
                skip_level = b.level
                in_toc = bool(_TOC_HEADING.match(key))
                b.skipped = True
                continue
        elif in_toc and b.kind == "para":
            # A contents list ends where ordinary text starts, heading or not.
            skip_level, in_toc = None, False
        if skip_level is not None:
            b.skipped = True
    return blocks


def _words(text: str) -> list[str]:
    return _WORD.findall(text)


def _is_wide(ch: str) -> bool:
    # Han, kana and hangul: one character carries about a word.
    o = ord(ch)
    return 0x2E80 <= o <= 0x9FFF or 0xAC00 <= o <= 0xD7AF or 0xF900 <= o <= 0xFAFF or 0x20000 <= o <= 0x2FFFF


def latin_share(text: str | None) -> float:
    """How much of a text's lettering is Latin script, 0..1 (1 for no letters).

    A Han or kana character counts as three letters, so a Chinese sentence with
    a couple of English product names still reads as Chinese."""
    latin = other = 0.0
    for ch in text or "":
        if not ch.isalpha():
            continue
        if ord(ch) < 0x250:
            latin += 1
        else:
            other += 3 if _is_wide(ch) else 1
    total = latin + other
    return latin / total if total else 1.0


def is_latin(text: str | None) -> bool:
    """Mostly Latin script. The embedding model reads English; prose in other
    scripts lands in one corner of its space whatever it says, so it is kept
    out of the embedding (the keyword index still has it)."""
    return latin_share(text) >= 0.5


def is_prose(text: str, min_words: int = 6, latin_only: bool = False) -> bool:
    """A real sentence or two about the project, not a command, a badge row or a link list."""
    if _CODE_START.match(text) or _FLUFF.match(text):
        return False
    if latin_only and not is_latin(text):
        return False
    tokens = text.split()
    words = _words(text)
    if len(words) < min_words or not tokens:
        return False
    if len(words) / len(tokens) < 0.6:
        return False
    if text.rstrip().endswith(":") and len(words) < 15:
        return False  # "Install it with:" and the like
    # Code-ish punctuation density.
    if sum(text.count(c) for c in "{}();=<>[]") > max(3, len(text) // 40):
        return False
    return True


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def readme_prose(md: str | None, max_words: int = 160, skip: tuple[str, ...] = (),
                 latin_only: bool = True) -> list[str]:
    """The README's real prose, in order: paragraphs and descriptive list items
    from outside the boilerplate sections, up to ``max_words``.

    ``skip`` holds texts already said elsewhere (the description), so they are
    not repeated. ``latin_only`` drops paragraphs written mostly in another
    script (see ``is_latin``).
    """
    seen = {_norm(s) for s in skip if s}
    out: list[str] = []
    count = 0
    for b in readme_blocks(md):
        if b.skipped or b.kind == "heading":
            continue
        min_words = 6 if b.kind == "para" else 4
        if not is_prose(b.text, min_words=min_words, latin_only=latin_only):
            continue
        key = _norm(b.text)
        if not key or key in seen or any(key in s for s in seen if len(key) > 20):
            continue
        seen.add(key)
        words = b.text.split()
        if count + len(words) > max_words:
            remaining = max_words - count
            if remaining >= 8:
                out.append(" ".join(words[:remaining]))
            break
        out.append(b.text)
        count += len(words)
    return out


def first_prose(md: str | None, max_chars: int = 320) -> str:
    """The first real paragraph of a README, markup stripped, cut at a word
    boundary to ``max_chars``. Empty string if there is none."""
    for b in readme_blocks(md):
        if b.skipped or b.kind != "para" or not is_prose(b.text):
            continue
        return truncate(b.text, max_chars)
    return ""


def truncate(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    cut = text[: max_chars - 1]
    # Prefer ending on a full sentence when one ends late enough.
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if end >= max_chars * 0.6:
        return cut[: end + 1]
    cut = cut.rsplit(" ", 1)[0].rstrip(",;:-")
    return cut + "…"


def readme_text(md: str | None) -> str:
    """All of the README's words with the markup and code gone. For the keyword index."""
    parts = [b.text for b in readme_blocks(md) if not (b.skipped and b.kind != "heading")]
    return "\n".join(parts)


# --- What gets embedded ------------------------------------------------------

def _get(obj, key):
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


#: Topics that only name a language. Left out of the embedding so projects
#: group by purpose; the language filter covers the rest.
LANGUAGE_TOPICS = frozenset({
    "python", "python3", "python 3", "rust", "rustlang", "rust-lang", "go", "golang", "javascript", "js",
    "typescript", "ts", "nodejs", "node", "node-js", "java", "kotlin", "c", "cpp", "c-plus-plus", "csharp",
    "ruby", "php", "swift", "scala", "elixir", "haskell", "lua", "zig", "dart",
})

#: Roughly what fits in MiniLM's 256 word pieces.
EMBED_MAX_WORDS = 190


def _latin(text: str) -> str:
    return text if is_latin(text) else ""


def compose_embedding_text(repo, max_words: int = EMBED_MAX_WORDS) -> str:
    """Name, description, topics, summary, then README prose, cut to fit the
    model's window. ``repo`` is a Repo row or a dict with the same keys.

    The language is left out on purpose: domains should group projects by what
    they do, not by what they are written in. The language filter handles that.
    """
    name = humanize_name(_get(repo, "full_name"))
    # Text in a script the model cannot read is left out, so a Chinese or
    # Russian project groups by its name and topics, not by its language.
    description = _latin(clean_inline(_get(repo, "description")))
    topics = [
        t.replace("-", " ") for t in parse_topics(_get(repo, "topics")) if t.lower() not in LANGUAGE_TOPICS
    ]
    summary = _latin(clean_inline(_get(repo, "summary")))

    head: list[str] = []
    if name:
        head.append(name + ".")
    if description:
        head.append(description.rstrip(".") + ".")
    if topics:
        head.append("Topics: " + ", ".join(topics) + ".")
    if summary and _norm(summary) != _norm(description):
        head.append(summary.rstrip(".") + ".")
    used = sum(len(h.split()) for h in head)
    prose = readme_prose(
        _get(repo, "readme"),
        max_words=max(0, max_words - used),
        skip=(description, summary),
    )
    text = " ".join(head + prose)
    words = text.split()
    if len(words) > max_words:
        text = " ".join(words[:max_words])
    return text.strip()


def keyword_document(repo, readme_words: int = 120) -> str:
    """Text for finding a cluster's distinctive words: topics, description,
    summary and the opening README prose."""
    topics = [t.replace("-", " ") for t in parse_topics(_get(repo, "topics"))]
    description = _latin(clean_inline(_get(repo, "description")))
    summary = _latin(clean_inline(_get(repo, "summary")))
    prose = readme_prose(_get(repo, "readme"), max_words=readme_words, skip=(description, summary))
    return "\n".join([". ".join(topics), description, summary, *prose])
