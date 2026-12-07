"""The shared JSON extractor used on every model answer."""
import pytest

from necromancer.utils.json_extract import JSONExtractError, extract_json_array, extract_json_object


def test_plain_object():
    assert extract_json_object('{"a": 1}') == {"a": 1}


def test_fenced_object_with_chatter():
    text = 'Sure! Here it is:\n```json\n{"verdict": "ELIGIBLE"}\n```\nHope that helps.'
    assert extract_json_object(text) == {"verdict": "ELIGIBLE"}


def test_reasoning_block_is_ignored():
    text = '<think>Maybe {"verdict": "INELIGIBLE"}? No.</think>\n{"verdict": "ELIGIBLE", "status": "COMPLETE"}'
    assert extract_json_object(text)["verdict"] == "ELIGIBLE"


def test_braces_inside_strings_do_not_cut_the_object():
    text = 'Answer: {"reason": "uses {curly} templates and } stray", "status": "DEAD"} done'
    assert extract_json_object(text) == {"reason": "uses {curly} templates and } stray", "status": "DEAD"}


def test_nested_object():
    assert extract_json_object('x {"a": {"b": [1, {"c": 2}]}} y') == {"a": {"b": [1, {"c": 2}]}}


def test_prefer_keys_skips_example_objects():
    text = 'The format is {"example": true}. My answer: {"verdict": "INELIGIBLE", "status": "DEAD"}'
    assert extract_json_object(text, prefer_keys=("verdict",))["status"] == "DEAD"


@pytest.mark.parametrize("text", [None, "", "   ", "no json here", "{broken: json", "[1, 2]"])
def test_no_object_raises(text):
    with pytest.raises(JSONExtractError):
        extract_json_object(text)


def test_array_with_expected_length():
    text = 'prefix [1] then ```json\n[{"a": 1}, {"a": 2}]\n```'
    assert extract_json_array(text, expected_len=2) == [{"a": 1}, {"a": 2}]
    assert extract_json_array("[1, 2, 3]") == [1, 2, 3]
    with pytest.raises(JSONExtractError):
        extract_json_array("[1]", expected_len=3)
