"""The README cleaner and the embedding text recipe."""
from necromancer.embeddings.text import (
    clean_inline,
    compose_embedding_text,
    first_prose,
    humanize_name,
    is_latin,
    is_prose,
    keyword_document,
    latin_share,
    parse_topics,
    readme_prose,
    readme_text,
    truncate,
)

NOISY = """<p align="center">
  <a href="https://x.dev"><img src="https://x.dev/logo.svg" width="120" alt="Logo" /></a>
</p>
<h1 align="center">Widget</h1>

[![Build](https://img.shields.io/badge/build-passing-green.svg)](https://ci.example.com)
[![npm](https://img.shields.io/npm/v/widget.svg)](https://npmjs.com/widget)
![screenshot](docs/shot.png)

<!-- a hidden comment about nothing -->

## Table of Contents
- [Install](#install)
- [Usage](#usage)

Widget turns **messy spreadsheets** into clean [JSON documents](https://json.org) you can query.
It keeps types intact and never guesses silently.

## Installation

```bash
npm install widget --save
```

Run `pip install widget` and you are done with this paragraph of setup prose.

## Features

- Reads CSV, XLSX and ODS files from disk or memory
- Streams large files without loading them whole

| Format | Read | Write |
|--------|------|-------|
| CSV    | yes  | yes   |

## License

MIT licensed, see the LICENSE file for the long boring details here.

[ci]: https://ci.example.com
"""


def test_badges_images_html_and_links_are_gone():
    text = readme_text(NOISY)
    for junk in ("shields.io", "img src", "<p", "https://", "logo.svg", "screenshot", "hidden comment", "[ci]"):
        assert junk not in text
    assert "JSON documents" in text  # link text survives, target does not


def test_code_tables_toc_and_boilerplate_sections_are_skipped():
    prose = " ".join(readme_prose(NOISY))
    assert "npm install" not in prose
    assert "pip install" not in prose          # inside the Installation section
    assert "| Format" not in prose and "CSV    | yes" not in prose
    assert "Usage" not in prose                 # the table of contents
    assert "MIT licensed" not in prose          # the License section
    assert "Reads CSV, XLSX and ODS files" in prose  # feature list items are kept


def test_first_prose_is_the_first_real_paragraph():
    fp = first_prose(NOISY)
    assert fp.startswith("Widget turns messy spreadsheets into clean JSON documents")
    assert "**" not in fp


def test_first_prose_empty_when_there_is_none():
    assert first_prose("[![b](https://x/b.svg)](https://x)\n\n```\ncode only\n```\n") == ""
    assert first_prose(None) == ""


def test_first_prose_is_cut_at_a_word_boundary():
    long_para = "This library does one thing well and " * 30
    out = first_prose(long_para, max_chars=120)
    assert len(out) <= 120
    assert out.endswith("…") or out.endswith(".")


def test_truncate_prefers_sentence_end():
    text = "First sentence is here and fairly long indeed. Second sentence goes on and on and on."
    assert truncate(text, 60) == "First sentence is here and fairly long indeed."


def test_is_prose_rejects_commands_and_fragments():
    assert not is_prose("npm install --save my-package and more words here")
    assert not is_prose("Install with:")
    assert not is_prose("foo(bar) { return baz[0]; } = qux;")
    assert is_prose("A small library that turns timestamps into readable relative dates.")


def test_clean_inline_strips_markup_and_emoji():
    assert clean_inline("🚀 **Fast** `json` parser \u2014 see https://example.com :tada:") == "Fast json parser \u2014 see"


def test_humanize_name():
    assert humanize_name("gajus/eslint-plugin-jsdoc") == "eslint plugin jsdoc"
    assert humanize_name("owner/FastAPI_utils") == "Fast API utils"


def test_parse_topics_accepts_json_lists_and_junk():
    assert parse_topics('["a", "b-c"]') == ["a", "b-c"]
    assert parse_topics(None) == []
    assert parse_topics("x, y") == ["x", "y"]


def test_compose_order_and_language_topics_left_out():
    repo = {
        "full_name": "acme/sheet-widget",
        "description": "Spreadsheets to JSON",
        "topics": '["csv", "python", "data-cleaning"]',
        "summary": "Converts spreadsheets into typed JSON.",
        "readme": NOISY,
    }
    text = compose_embedding_text(repo)
    assert text.startswith("sheet widget. Spreadsheets to JSON. Topics: csv, data cleaning. Converts spreadsheets")
    assert "python" not in text.split("Converts")[0]
    assert "Widget turns messy spreadsheets" in text
    assert "shields" not in text and "npm install" not in text


def test_compose_respects_the_word_budget():
    repo = {"full_name": "a/b", "description": "d", "readme": ("Plain words that describe the thing. " * 200)}
    assert len(compose_embedding_text(repo, max_words=50).split()) <= 50


def test_compose_skips_readme_text_that_repeats_the_description():
    repo = {"full_name": "a/b", "description": "A tiny tool that formats dates nicely for humans",
            "readme": "# b\n\nA tiny tool that formats dates nicely for humans\n\nIt also parses them back again from text."}
    text = compose_embedding_text(repo)
    assert text.count("formats dates nicely") == 1
    assert "parses them back" in text


def test_keyword_document_has_topics_and_prose():
    doc = keyword_document({"topics": '["home-assistant"]', "description": "HA thing", "readme": NOISY})
    assert "home assistant" in doc and "HA thing" in doc and "messy spreadsheets" in doc


CJK_DESC = "基于 AI 的智能代码审查与分析机器人，具备主动探索代码库的能力，支持多种语言"


def test_latin_share_weighs_han_characters_as_words():
    assert latin_share("A plain English sentence") == 1.0
    assert latin_share("") == 1.0
    assert not is_latin(CJK_DESC)
    assert is_latin("Fast JSON parser 快速")  # a stray word of another script does not flip it


def test_non_latin_prose_stays_out_of_the_embedding_but_not_the_index():
    from necromancer.search.fts import index_fields

    repo = {"full_name": "acme/code-review-bot", "description": CJK_DESC, "topics": '["code-review", "llm"]',
            "readme": f"# bot\n\n{CJK_DESC}。这是一个很长的段落，用来说明这个项目做什么以及如何使用它。\n\n"
                      "Reviews pull requests with a language model and leaves comments on the diff."}
    text = compose_embedding_text(repo)
    assert "基于" not in text and "这是" not in text
    assert text.startswith("code review bot.") and "code review" in text and "Reviews pull requests" in text

    class Row:  # index_fields reads attributes, like a Repo row
        full_name, description, topics, summary = repo["full_name"], repo["description"], repo["topics"], None
        readme = repo["readme"]

    assert "基于" in index_fields(Row)["description"]
