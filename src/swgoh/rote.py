"""Rise of the Empire missions and the squads that clear them, backed by rote.json.

Regenerate with `python scripts/refresh_rote.py <comlink_url>`.
"""
from __future__ import annotations

import json
from functools import lru_cache
from importlib import resources


@lru_cache(maxsize=1)
def _document() -> dict:
    try:
        text = resources.files("swgoh.data").joinpath("rote.json").read_text("utf-8")
        return json.loads(text)
    except (FileNotFoundError, ValueError, ModuleNotFoundError):
        return {}


def missions() -> list[dict]:
    return _document().get("missions", [])


def mission_ids() -> set[str]:
    return {m["id"] for m in missions()}


def journey_units() -> frozenset[str]:
    """Units unlocked through a Journey Guide quest rather than by farming shards."""
    return frozenset(_document().get("journey_units", []))


def data_source() -> dict:
    """{"source": url, "fetched": iso date} for crediting where the teams come from."""
    return _document().get("_meta", {})
