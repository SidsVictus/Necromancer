"""The one place the API reaches the export and search services.

They are imported lazily, on first use, so the server starts (and
``/api/health`` answers) even when one is missing or slow to load. A missing
service becomes a 503 with a plain message. Tests swap in fakes with
``override``.
"""
from __future__ import annotations

import importlib
import threading

from necromancer.api.errors import ApiError

MODULES = {
    "shape": ("necromancer.export.shape", "The project data is not available on this server yet."),
    "search": ("necromancer.search.service", "Search is not available on this server yet."),
}

_overrides: dict[str, object] = {}
_loaded: dict[str, object] = {}
_lock = threading.Lock()


def override(name: str, obj) -> None:
    _overrides[name] = obj


def reset() -> None:
    _overrides.clear()
    _loaded.clear()


def get(name: str):
    if name in _overrides:
        return _overrides[name]
    if name in _loaded:
        return _loaded[name]
    module_name, message = MODULES[name]
    with _lock:
        if name in _loaded:
            return _loaded[name]
        try:
            module = importlib.import_module(module_name)
        except ImportError as exc:
            raise ApiError(503, "service_unavailable", message) from exc
        _loaded[name] = module
        return module


def call(name: str, func: str, *args, **kwargs):
    module = get(name)
    fn = getattr(module, func, None)
    if fn is None:
        _, message = MODULES[name]
        raise ApiError(503, "service_unavailable", message)
    return fn(*args, **kwargs)


def available(name: str) -> bool:
    try:
        get(name)
        return True
    except ApiError:
        return False
