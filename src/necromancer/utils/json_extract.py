"""Pull a JSON object or array out of a model's answer.

Models wrap JSON in code fences, prepend reasoning, or add a sentence after
it. This finds the first complete JSON value instead of trusting a regex,
so nested braces inside a string ("reason": "uses {curly} templates") do not
cut the object short.
"""
import json
import re
from typing import Any

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE = re.compile(r"```(?:json|JSON)?\s*(.*?)```", re.DOTALL)
_DECODER = json.JSONDecoder()


class JSONExtractError(ValueError):
    """The text holds no JSON value of the kind asked for."""


def _candidates(text: str) -> list[str]:
    """Texts worth searching, most likely first."""
    cleaned = _THINK.sub("", text).strip()
    out =[m.group(1).strip() for m in _FENCE.finditer(cleaned)]
    out.append(cleaned)
    return out


def _scan(text: str, opener: str, want: type) -> list[Any]:
    found = []
    pos = text.find(opener)
    while pos != -1:
        try:
            value, end = _DECODER.raw_decode(text, pos)
        except json.JSONDecodeError:
            pos = text.find(opener, pos + 1)
            continue
        if isinstance(value, want):
            found.append(value)
            pos = text.find(opener, end)
        else:
            pos = text.find(opener, pos + 1)
    return found


def extract_json_object(text: str | None, prefer_keys: tuple[str, ...] = ()) -> dict:
    """Return the JSON object in ``text``.

    With ``prefer_keys``, the first object holding any of those keys wins, so
    an example object quoted in the model's reasoning loses to the answer.
    """
    if not text or not text.strip():
        raise JSONExtractError("empty answer")
    objects: list[dict] = []
    for chunk in _candidates(text):
        try:
            whole = json.loads(chunk)
        except (json.JSONDecodeError, ValueError):
            whole = None
        if isinstance(whole, dict):
            objects.append(whole)
        objects.extend(_scan(chunk, "{", dict))
    if not objects:
        raise JSONExtractError(f"no JSON object in answer: {text[:200]!r}")
    if prefer_keys:
        for obj in objects:
            if any(k in obj for k in prefer_keys):
                return obj
    return objects[0]


def extract_json_array(text: str | None, expected_len: int | None = None) -> list:
    """Return the JSON array in ``text``; with ``expected_len``, only one of that length."""
    if not text or not text.strip():
        raise JSONExtractError("empty answer")
    for chunk in _candidates(text):
        try:
            whole = json.loads(chunk)
        except (json.JSONDecodeError, ValueError):
            whole = None
        arrays = ([whole] if isinstance(whole, list) else []) + _scan(chunk, "[", list)
        for arr in arrays:
            if expected_len is None or len(arr) == expected_len:
                return arr
    raise JSONExtractError(f"no JSON array (len={expected_len}) in answer: {text[:200]!r}")
