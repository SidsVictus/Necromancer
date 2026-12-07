"""Plain-text helpers: strip README and description markup down to prose.

Used by the craft score (how much real prose a README has) and by the public
repo shape (epitaph, excerpt, keywords). Nothing here invents words: it only
removes markup, badges, links and emoji from text the repo already has.
"""
import re
import unicodedata

_FENCE = re.compile(r"^\s*(```|~~~).*?^\s*\1[^\n]*$", re.S | re.M)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
_HTML_TAG = re.compile(r"</?[a-zA-Z][^>]*>")
_HTML_ENTITY = re.compile(r"&(nbsp|amp|lt|gt|quot|#39|#x27);")
_MD_IMAGE = re.compile(r"!\[[^\]]*\](\([^)]*\)|\[[^\]]*\])")
_MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_MD_REF_LINK = re.compile(r"\[([^\]]+)\]\[[^\]]*\]")
_MD_REF_DEF = re.compile(r"^\s*\[[^\]]+\]:\s*\S+.*$", re.M)
_RST_LINK = re.compile(r"`([^`<]+?)\s*<[^>]+>`_{1,2}")
_RST_ROLE = re.compile(r":[a-z]+:`([^`]+)`")
_RST_SUB = re.compile(r"\|[^|\s][^|]*\|_{0,2}")
_URL = re.compile(r"\b(?:https?://|www\.)\S+", re.I)
_SHORTCODE = re.compile(r":[a-z0-9_+\-]+:")
_EMPHASIS = re.compile(r"(\*{1,3}|_{2,3}|`+|~~)")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s*")
_UNDERLINE = re.compile(r"^\s*([=\-~^\"'`#*+]){3,}\s*$")
_LIST_ITEM = re.compile(r"^\s*([-*+•]|\d+[.)])\s+")
_QUOTE = re.compile(r"^\s*(>\s?)+")
_SPACES = re.compile(r"\s+")


# Figure dash, en dash, em dash, horizontal bar. Written as escapes on purpose:
# the project keeps these characters out of its own files and its own pages.
_DASH_CHARS = "\u2012\u2013\u2014\u2015"
_ANY_DASH = re.compile(f"[{_DASH_CHARS}]")
_DASH_IN_RANGE = re.compile(rf"(?<=\d)\s*[{_DASH_CHARS}]\s*(?=\d)")
_DASH_IN_WORD = re.compile(rf"(?<=\w)[\u2012\u2013](?=\w)")
_DASH_BREAK = re.compile(rf"\s*[{_DASH_CHARS}]+\s*")


def no_dashes(text: str) -> str:
    """The same text without em or en dashes.

    A dash between digits or inside a word becomes a hyphen ("2019-2021",
    "client-server"). A dash used as a break in a sentence becomes a comma.
    """
    if not text or not _ANY_DASH.search(text):
        return text
    t = _DASH_IN_RANGE.sub("-", text)
    t = _DASH_IN_WORD.sub("-", t)
    t = _DASH_BREAK.sub(", ", t)
    t = re.sub(r"([(\[]),\s*", r"\1", t)              # "(, x"   -> "(x"
    t = re.sub(r"([,;:.!?])\s*,\s+", r"\1 ", t)        # "a:, b"  -> "a: b"
    t = re.sub(r",\s*([.;:!?)\]])", r"\1", t)          # "a, ."   -> "a."
    return t.strip(", ")


def scrub_dashes(obj):
    """no_dashes over every string value in a nested dict or list. Keys are left alone."""
    if isinstance(obj, str):
        return no_dashes(obj)
    if isinstance(obj, dict):
        return {k: scrub_dashes(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [scrub_dashes(v) for v in obj]
    return obj


def strip_emoji(text: str) -> str:
    """Drop emoji and pictographs (symbol-other code points, joiners, variation selectors)."""
    out = []
    for ch in text:
        cat = unicodedata.category(ch)
        if cat == "So" or ch in "‍️︎" or 0x1F000 <= ord(ch) <= 0x1FAFF:
            continue
        out.append(ch)
    return "".join(out)


def strip_inline(text: str) -> str:
    """Remove inline markup from one block, keeping the words."""
    if not text:
        return ""
    t = _HTML_COMMENT.sub(" ", text)
    t = _HTML_TAG.sub(" ", t)
    t = _HTML_ENTITY.sub(lambda m: {"nbsp": " ", "amp": "&", "lt": "<", "gt": ">", "quot": '"'}.get(m.group(1), "'"), t)
    t = _MD_IMAGE.sub(" ", t)
    # Badges are images inside links; once the image is gone the link is empty.
    t = re.sub(r"\[\s*\](\([^)]*\)|\[[^\]]*\])", " ", t)
    t = _MD_LINK.sub(lambda m: m.group(1), t)
    t = _MD_REF_LINK.sub(lambda m: m.group(1), t)
    t = _RST_LINK.sub(lambda m: m.group(1), t)
    t = _RST_ROLE.sub(lambda m: m.group(1), t)
    t = _RST_SUB.sub(" ", t)
    t = _URL.sub(" ", t)
    t = _SHORTCODE.sub(" ", t)
    t = strip_emoji(t)
    t = _EMPHASIS.sub("", t)
    t = t.replace("[]", " ").replace("()", " ")
    return _SPACES.sub(" ", t).strip()


def _blocks(readme: str) -> list[str]:
    """README split into blank-line separated blocks, code and comments removed."""
    t = readme.replace("\r\n", "\n").replace("\r", "\n")
    t = _HTML_COMMENT.sub("\n", t)
    t = _FENCE.sub("\n", t)
    t = _MD_REF_DEF.sub("", t)
    return [b for b in re.split(r"\n\s*\n", t) if b.strip()]


def _prose_lines(block: str) -> list[str] | None:
    """The prose lines of a block, or None if the block is not prose at all."""
    lines = block.split("\n")
    first = lines[0]
    # Code, RST directives, tables and lists are not prose.
    if first.startswith(("    ", "\t")) or first.lstrip().startswith(("..", "|", ">>>", "$ ", "+--", "<img", "<p align")):
        return None
    if all(_LIST_ITEM.match(line) or not line.strip() for line in lines):
        return None
    keep = []
    for line in lines:
        if _UNDERLINE.match(line):
            if keep:
                keep.pop()  # the line above was an RST heading
            continue
        if _HEADING.match(line) and line.lstrip().startswith("#"):
            continue
        if line.lstrip().startswith("|") and line.rstrip().endswith("|"):
            continue
        keep.append(_QUOTE.sub("", line))
    return keep or None


def prose_paragraphs(readme: str | None) -> list[str]:
    """Paragraphs of real prose from a README, markup stripped, in order."""
    if not readme:
        return []
    out = []
    for block in _blocks(readme):
        lines = _prose_lines(block)
        if not lines:
            continue
        text = strip_inline(" ".join(line.strip() for line in lines))
        words = text.split()
        if len(words) < 6 or len(text) < 30:
            continue
        letters = sum(c.isalpha() for c in text)
        if letters < 0.6 * len(text):
            continue  # mostly symbols, numbers or leftovers
        if not re.search(r"[a-z]{3,}", text):
            continue  # a shouted banner, not a sentence
        out.append(text)
    return out


def readme_facts(readme: str | None) -> dict:
    """Counts the craft score reads: prose words, headings, code blocks."""
    if not readme:
        return {"words": 0, "headings": 0, "code_blocks": 0, "has_usage": False}
    t = readme.replace("\r\n", "\n")
    headings = len(re.findall(r"^\s{0,3}#{1,6}\s+\S", t, re.M))
    headings += len(re.findall(r"^\S.*\n([=\-~^]){3,}\s*$", t, re.M))
    headings += len(re.findall(r"<h[1-6][\s>]", t, re.I))
    code_blocks = len(re.findall(r"^\s*(```|~~~)", t, re.M)) // 2
    code_blocks += len(re.findall(r"^\.\. code(-block)?::|::\s*$", t, re.M))
    has_usage = bool(re.search(
        r"^\s{0,3}(#{1,6}\s*|<h[1-6][^>]*>\s*)?(usage|example|examples|getting started|quick ?start|install|installation|how to use)\b",
        t, re.I | re.M))
    words = sum(len(p.split()) for p in prose_paragraphs(readme))
    return {"words": words, "headings": headings, "code_blocks": code_blocks, "has_usage": has_usage}


def clip(text: str, limit: int) -> str:
    """Cut text to at most ``limit`` characters, at a sentence end if one is close, else at a word."""
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s)", cut)]
    if ends and ends[-1] >= limit * 0.5:
        return cut[: ends[-1]].strip()
    cut = cut[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:- ")
    return cut + "…"


def first_sentence(text: str) -> str:
    """The first sentence, if the text has more than one and the first says something."""
    parts = re.split(r"(?<=[a-z0-9)\]])[.!?]\s+(?=[A-Z0-9])", text, maxsplit=1)
    if len(parts) == 2 and len(parts[0].split()) >= 4:
        return parts[0]
    return text


def plain_sentence(text: str | None, name: str | None = None, limit: int = 200) -> str:
    """Clean a description into one plain sentence: no emoji, badges, links or trailing dots."""
    if not text:
        return ""
    t = strip_inline(text)
    if name:
        # "fastgrab - a fast screenshot tool" -> "a fast screenshot tool"
        t = re.sub(r"^" + re.escape(name) + r"\s*(:|-|\u2013|\u2014|\|)\s+", "", t, flags=re.I)
    t = t.strip(" -\u2013\u2014|:;,")
    if not t:
        return ""
    t = first_sentence(t)
    t = clip(t, limit).rstrip("…")
    t = t.rstrip(" .!?,;:…")
    if not t:
        return ""
    t = t[0].upper() + t[1:]
    return t + "."
