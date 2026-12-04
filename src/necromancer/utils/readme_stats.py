"""Content fingerprints computed locally from text we already hold.

No network, no API points: every function here runs on README bytes that are
already in the snapshot (benchmark) or in the DB column (production).

The link-dump rule needs BOTH thresholds:
  - share of non-empty README lines that are `- [name](url)` bullets
  - an absolute number of those bullets
A short README that happens to be a nav/plugin/feature list (dprint: 26 link
lines of 37) has a high ratio but is not a generated dump; a real dump has
thousands. Corpus audit 2026-09-28: ratio>=60% alone flagged 19/5040, of which
6 were false positives (all with <=49 link lines) and 13 were dumps (>=61).
"""
import re

LINK_LINE = re.compile(r"^\s*[-*+]\s*\[[^\]]+\]\(https?://")

# >= this share of non-empty README lines being `- [name](url)` bullets ...
LINK_DUMP_PCT = 60
# ... AND at least this many of them = generated link dump.
MIN_LINK_LINES = 50


def _counts(readme: str | None) -> tuple[int, int]:
    """(link-bullet lines, non-empty lines)."""
    if not readme:
        return 0, 0
    lines = [line for line in readme.splitlines() if line.strip()]
    return sum(1 for line in lines if LINK_LINE.match(line)), len(lines)


def link_line_ratio(readme: str | None) -> float:
    """Fraction of non-empty README lines that are bullet links. 0.0 when no text."""
    link_lines, total_lines = _counts(readme)
    if not total_lines:
        return 0.0
    return link_lines / total_lines


def link_line_pct(readme: str | None) -> int:
    """link_line_ratio as a whole-number percentage (0-100)."""
    return round(100 * link_line_ratio(readme))


def link_line_count(readme: str | None) -> int:
    """Number of `- [name](url)` bullet lines."""
    return _counts(readme)[0]


def link_dump_reason(readme: str | None) -> str | None:
    """Why this README is a generated link dump, or None if it is not."""
    link_lines, total_lines = _counts(readme)
    if not total_lines:
        return None
    pct = round(100 * link_lines / total_lines)
    if pct >= LINK_DUMP_PCT and link_lines >= MIN_LINK_LINES:
        return (
            f"README link-ratio {pct}% ({link_lines} link bullets) "
            f">= {LINK_DUMP_PCT}% / {MIN_LINK_LINES} lines (generated link dump)"
        )
    return None


def looks_like_link_dump(readme: str | None) -> bool:
    return link_dump_reason(readme) is not None
