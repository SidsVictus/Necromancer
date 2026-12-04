"""Read a search query with plain rules, no LLM.

Pulls language hints ("in rust", "for python", "golang ...") out into a
filter and picks the words worth matching in the keyword index.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

#: Spelling -> GitHub language names it stands for.
LANGUAGE_ALIASES: dict[str, tuple[str, ...]] = {
    "python": ("Python",), "python3": ("Python",), "py": ("Python",),
    "rust": ("Rust",), "rustlang": ("Rust",),
    "go": ("Go",), "golang": ("Go",),
    "javascript": ("JavaScript",), "js": ("JavaScript",),
    "typescript": ("TypeScript",), "ts": ("TypeScript",),
    "node": ("JavaScript", "TypeScript"), "nodejs": ("JavaScript", "TypeScript"),
    "node.js": ("JavaScript", "TypeScript"), "deno": ("TypeScript", "JavaScript"),
    "bun": ("TypeScript", "JavaScript"),
    "java": ("Java",), "kotlin": ("Kotlin",), "scala": ("Scala",),
    "c++": ("C++",), "cpp": ("C++",), "c#": ("C#",), "csharp": ("C#",), "c": ("C",),
    "ruby": ("Ruby",), "php": ("PHP",), "swift": ("Swift",), "elixir": ("Elixir",),
    "haskell": ("Haskell",), "zig": ("Zig",), "lua": ("Lua",), "dart": ("Dart",),
}

#: These are also ordinary words (or too short), so they count only after a
#: preposition: "in go", "for c", "with node", not "go to definition".
NEEDS_PREPOSITION = {"go", "c", "py", "js", "ts", "node", "bun", "dart", "swift"}

_PREP = r"(?:written\s+in|built\s+(?:in|with|for)|implemented\s+in|in|for|with|using|on)"
_LANG_ALT = "|".join(sorted((re.escape(k) for k in LANGUAGE_ALIASES), key=len, reverse=True))
_PREP_RE = re.compile(rf"(?<![\w.+#-]){_PREP}\s+({_LANG_ALT})(?![\w+#-])", re.I)
_BARE_RE = re.compile(rf"(?<![\w.+#-])({_LANG_ALT})(?![\w+#-])", re.I)
_PAREN_RE = re.compile(rf"\(\s*({_LANG_ALT})\s*\)", re.I)

#: Words that carry no meaning for the keyword index (the vector search still sees them).
QUERY_FILLER = frozenset("""
a an the and or of for to in on with without by from at as is are be into that this these those it its
i me my we our you your need needs want wants looking look find finding search something some any
library libraries lib package packages tool tools tooling project projects repo repos thing way ways app
how what which best good simple easy small fast lightweight using use can could should would
""".split())

_WORD = re.compile(r"[\w][\w+#.-]*", re.UNICODE)


@dataclass
class ParsedQuery:
    original: str
    text: str                        # what the vector search embeds
    languages: list[str] = field(default_factory=list)   # GitHub language names hinted at
    terms: list[str] = field(default_factory=list)       # words for the keyword index


def parse_query(query: str) -> ParsedQuery:
    original = (query or "").strip()
    text = original
    languages: list[str] = []

    def take(match: re.Match) -> str:
        key = match.group(1).lower()
        for lang in LANGUAGE_ALIASES.get(key, ()):
            if lang not in languages:
                languages.append(lang)
        return " "

    text = _PAREN_RE.sub(take, text)
    text = _PREP_RE.sub(take, text)

    def take_bare(match: re.Match) -> str:
        key = match.group(1).lower()
        if key in NEEDS_PREPOSITION:
            return match.group(0)
        return take(match)

    stripped = _BARE_RE.sub(take_bare, text)
    # Do not strip the query down to nothing ("python" alone is a search for python things).
    if re.search(r"\w", stripped):
        text = stripped
    else:
        languages = []
        text = original
    text = re.sub(r"\s+", " ", text).strip(" ,.;:-")

    return ParsedQuery(original=original, text=text or original, languages=languages, terms=terms_of(text))


def terms_of(text: str) -> list[str]:
    """The words worth looking up in the keyword index, in order, no repeats."""
    terms: list[str] = []
    for w in _WORD.findall((text or "").lower()):
        w = w.strip(".-")
        if len(w) < 2 or w in QUERY_FILLER or w in terms:
            continue
        terms.append(w)
    return terms
