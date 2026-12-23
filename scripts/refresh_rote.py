#!/usr/bin/env python3
"""Regenerate src/swgoh/data/rote.json (Rise of the Empire missions + proven teams).

Two sources, merged on the game's own mission zone ids:

- Holotables (https://holotables.xyz/tb) — which squads players actually cleared
  each mission with, and how often. One plain GET per phase, six in total.
- Comlink — what each mission is worth and the game's own entry rules (star and
  relic floors, mandatory units).

Usage:
    python scripts/refresh_rote.py [comlink_url] [html_dir]   # default http://localhost:3200

Pass a directory holding already-saved p1.html … p6.html as the second argument
to skip the Holotables download.
"""
from __future__ import annotations

import json
import re
import sys
import time
from datetime import date
from html import unescape
from pathlib import Path

import httpx

SITE = "https://holotables.xyz/tb"
PHASES = range(1, 7)
TB_ID = "t05D"
TABLES = "32"  # Comlink GameDataItems: AllTables
CAMPAIGNS = "274877906944"  # Comlink GameDataItems: CampaignDefinitions (~54 MB)
RELIC_TIER_OFFSET = 2  # the game stores Relic 5 as tier 7
OUT = Path(__file__).resolve().parents[1] / "src" / "swgoh" / "data" / "rote.json"
LANES = {"ds": "Dark Side", "mx": "Mixed", "ls": "Light Side"}


def _attr(tag: str, name: str) -> str:
    m = re.search(rf'\s{name}="([^"]*)"', tag)
    return unescape(m.group(1)) if m else ""


def _text(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", "", html)).split())


def _counts(title: str) -> list[int]:
    """[full, partial, failed] out of "29 full, 0 partial, 3 failed"."""
    out = []
    for word in ("full", "partial", "failed"):
        m = re.search(rf"([\d,]+) {word}(?![ \w]*clear)", title)
        out.append(int(m.group(1).replace(",", "")) if m else 0)
    return out


def parse_team(li: str) -> dict:
    units, relics, omicrons = [], [], []
    # Each unit starts at its own data-id; split there so badges stay with their unit.
    for chunk in re.split(r'(?=<span class="tu[ "])', li)[1:]:
        base_id = _attr(chunk[: chunk.index(">") + 1], "data-id")
        units.append(base_id)
        relic = re.search(r'<span class="rb"[^>]*>(\d+)</span>', chunk)
        relics.append(int(relic.group(1)) if relic else 0)
        if '<span class="zo o"' in chunk:
            omicrons.append(base_id)
    rec = re.search(r'<span class="tbs-rec[^>]*>', li)
    full, partial, failed = _counts(_attr(rec.group(0), "title")) if rec else (0, 0, 0)
    auto = _attr(li[: li.index(">") + 1], "data-auto")
    team = {"units": units, "full": full, "partial": partial, "failed": failed}
    if any(relics):
        team["relics"] = relics
    if omicrons:
        team["omicrons"] = omicrons
    if auto:
        team["auto"] = int(auto)
    return team


def parse_mission(article: str, phase: int, planet: str, lane: str) -> dict:
    head = article[: article.index(">") + 1]
    requires = re.search(r'<span class="tbm-hq">(.*?)</span></h3>', article, re.S)
    relic = re.search(r'<p class="tbm-req">Relic (\d+)\+', article)
    rate = re.search(r'<span class="tbm-rate[^>]*>', article)
    where = re.search(r'<button[^>]*class="tbm-where"[^>]*>(.*?)</button>', article, re.S)
    full, partial, failed = _counts(_attr(rate.group(0), "title")) if rate else (0, 0, 0)
    teams = [parse_team(li) for li in re.findall(r'<li class="tbs.*?</li>', article, re.S)]
    return {
        "id": _attr(head, "data-zone"),
        "phase": phase,
        "planet": planet,
        "lane": lane,
        "kind": _attr(head, "data-kind"),
        "label": _attr(head, "data-label"),
        "where": _text(where.group(1)) if where else "",
        "requires": _text(requires.group(1)).lstrip(": ") if requires else "",
        "min_relic": int(relic.group(1)) if relic else 0,
        "full": full,
        "partial": partial,
        "failed": failed,
        # A team nobody has cleared with is a warning, not a recommendation.
        "teams": [t for t in teams if t["full"] and all(t["units"])],
    }


def parse_phase(html: str, phase: int) -> list[dict]:
    missions = []
    for section in re.split(r'(?=<section class="tbp )', html)[1:]:
        head = section[: section.index(">") + 1]
        planet, lane = _attr(head, "data-name"), LANES.get(_attr(head, "data-lane"), "")
        for article in re.findall(r'<article class="tbm.*?</article>', section, re.S):
            missions.append(parse_mission(article, phase, planet, lane))
    return missions


def fetch_pages(html_dir: Path | None) -> dict[int, str]:
    if html_dir:
        return {p: (html_dir / f"p{p}.html").read_text(encoding="utf-8") for p in PHASES}
    pages = {}
    for p in PHASES:
        print(f"fetching phase {p}...")
        resp = httpx.get(SITE, params={"phase": p}, timeout=90)
        resp.raise_for_status()
        pages[p] = resp.text
        time.sleep(3)  # someone's community site — take it slowly
    return pages


def _missions(node):
    """Every mission dict nested anywhere in a campaign definition."""
    if isinstance(node, dict):
        if node.get("entryCategoryAllowed"):
            yield node
        for child in node.values():
            yield from _missions(child)
    elif isinstance(node, list):
        for child in node:
            yield from _missions(child)


def fetch_rules(comlink: str) -> tuple[dict[str, dict], list[str]]:
    """(mission zone id -> the game's own points and entry rules, Journey Guide units)."""

    def data(version: str, **query) -> dict:
        body = {"payload": {"version": version, "includePveUnits": False, **query}, "enums": False}
        resp = httpx.post(f"{comlink}/data", json=body, timeout=120)
        resp.raise_for_status()
        return resp.json()

    meta = httpx.post(f"{comlink}/metadata", json={"payload": {}}, timeout=60)
    meta.raise_for_status()
    version = meta.json()["latestGamedataVersion"]

    best = {}
    for table in data(version, items=TABLES).get("table", []):
        scores = [int(r["value"].split(":")[1]) for r in table["row"] if r["value"].startswith("GALACTIC_SCORE:")]
        if scores:
            best[table["id"]] = max(scores)
    segment = data(version, requestSegment=2)
    tb = next(t for t in segment["territoryBattleDefinition"] if t["id"] == TB_ID)
    journey = sorted({g["unitBaseId"] for g in segment.get("unitGuideDefinition", []) if g.get("unitBaseId")})
    campaign = [c for c in data(version, items=CAMPAIGNS).get("campaign", []) if c["id"] == TB_ID]
    entry = {m["id"]: m["entryCategoryAllowed"] for m in _missions(campaign)}

    rules = {}
    for z in tb["strikeZoneDefinition"] + tb["covertZoneDefinition"]:
        allowed = entry.get(z["campaignElementIdentifier"]["campaignMissionId"], {})
        relic_tier = allowed.get("minimumRelicTier", 0)
        rules[z["zoneDefinition"]["zoneId"]] = {
            # Special missions have no encounter table: they pay rewards, not points.
            "points": best.get(z.get("encounterRewardTableId"), 0),
            "min_stars": allowed.get("minimumUnitRarity", 0),
            "min_units": allowed.get("minimumRequiredUnitQuantity", 0),
            "game_relic": max(0, relic_tier - RELIC_TIER_OFFSET),
            "mandatory": [u["id"] for u in allowed.get("mandatoryRosterUnit", [])],
        }
    return rules, journey


def main() -> None:
    comlink = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:3200").rstrip("/")
    html_dir = Path(sys.argv[2]).expanduser() if len(sys.argv) > 2 else None

    missions = [m for p, html in fetch_pages(html_dir).items() for m in parse_phase(html, p)]
    # The page layout is theirs to change; refuse to overwrite good data with nothing.
    if len(missions) < 80 or not any(m["teams"] for m in missions):
        raise SystemExit(f"only parsed {len(missions)} missions — has the Holotables page changed?")

    print("fetching mission points and entry rules from Comlink...")
    rules, journey = fetch_rules(comlink)
    for m in missions:
        rule = rules.get(m["id"])
        if not rule:
            raise SystemExit(f"Comlink has no mission {m['id']} — the two sources disagree")
        game_relic = rule.pop("game_relic")
        if game_relic != m["min_relic"]:
            print(f"  {m['id']}: Holotables says R{m['min_relic']}, the game says R{game_relic}; using the game")
        m.update(rule, min_relic=game_relic)

    doc = {
        "_meta": {"source": SITE, "fetched": date.today().isoformat()},
        # Unlocked by a long Journey Guide quest rather than by farming shards.
        "journey_units": journey,
        "missions": missions,
    }
    OUT.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"wrote {len(missions)} missions, {sum(len(m['teams']) for m in missions)} teams to {OUT}")


if __name__ == "__main__":
    main()
