"""Unit tests for the local README link-ratio fingerprint (no network)."""
from necromancer.utils.readme_stats import (
    LINK_DUMP_PCT,
    MIN_LINK_LINES,
    link_dump_reason,
    link_line_count,
    link_line_pct,
    link_line_ratio,
    looks_like_link_dump,
)

PROSE = "# Tool\n\nInstall it and run it.\n\n## Usage\n\n```py\nrun()\n```\n"
DUMP = "\n".join(f"- [proj{i}](https://github.com/u/{i})" for i in range(60))


def _mixed(n_links: int, n_prose: int) -> str:
    lines = [f"- [a{i}](https://x.com/{i})" for i in range(n_links)]
    lines += [f"Prose sentence number {i} about the tool." for i in range(n_prose)]
    return "\n".join(lines)


def test_thresholds():
    assert LINK_DUMP_PCT == 60
    assert MIN_LINK_LINES == 50


def test_empty_and_none_are_zero():
    assert link_line_ratio(None) == 0.0
    assert link_line_ratio("") == 0.0
    assert link_line_ratio("   \n\n  ") == 0.0
    assert link_line_pct(None) == 0
    assert link_line_count(None) == 0
    assert not looks_like_link_dump(None)


def test_prose_readme_has_zero_ratio():
    assert link_line_ratio(PROSE) == 0.0
    assert link_line_pct(PROSE) == 0
    assert not looks_like_link_dump(PROSE)


def test_pure_link_list_is_flagged():
    assert link_line_ratio(DUMP) == 1.0
    assert link_line_pct(DUMP) == 100
    assert link_line_count(DUMP) == 60
    assert looks_like_link_dump(DUMP)
    assert link_dump_reason(DUMP).startswith("README link-ratio 100%")


def test_mixed_readme_is_not_flagged():
    readme = _mixed(3, 7)
    assert link_line_pct(readme) == 30
    assert not looks_like_link_dump(readme)
    assert link_dump_reason(readme) is None


def test_ratio_threshold_is_inclusive_at_60():
    at, below = _mixed(60, 40), _mixed(59, 41)
    assert link_line_pct(at) == 60 and looks_like_link_dump(at)
    assert link_line_pct(below) == 59 and not looks_like_link_dump(below)


def test_min_link_lines_gate_blocks_high_ratio_short_readme():
    """dprint/dprint: 26 link lines of 37 = 70%, but it is a plugin list, not a dump."""
    short = _mixed(26, 11)
    assert link_line_pct(short) == 70
    assert not looks_like_link_dump(short)
    assert link_dump_reason(short) is None

    assert not looks_like_link_dump(_mixed(49, 21))  # just under the gate
    assert looks_like_link_dump(_mixed(50, 10))      # exactly at the gate


def test_link_dump_reason_states_both_numbers():
    reason = link_dump_reason(_mixed(50, 10))
    assert "link-ratio 83%" in reason
    assert "50 link bullets" in reason
    assert f">= {LINK_DUMP_PCT}% / {MIN_LINK_LINES} lines" in reason


def test_indented_star_and_plus_bullets_count():
    readme = "  - [a](https://a.com)\n* [b](http://b.com)\n+ [c](https://c.com)"
    assert link_line_ratio(readme) == 1.0
    assert not looks_like_link_dump(readme)  # too short


def test_non_http_and_bare_links_do_not_count():
    readme = "- [a](./docs.md)\n- https://bare.link\n- [a](https://ok.com)"
    assert link_line_pct(readme) == 33
