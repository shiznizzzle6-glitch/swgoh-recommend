"""swgoh-comlink source (self-hosted / hosted game-data proxy).

Comlink returns the richest data straight from the game servers, but requires
running the container (https://github.com/swgoh-utils/swgoh-comlink). This
adapter is best-effort: it maps the documented Comlink player schema into our
models and degrades gracefully (rather than crashing) when a field is missing.
Validate it against your own instance before trusting mod-level detail.
"""
from __future__ import annotations

from typing import Any

import httpx

from ..models import Guild, GuildMember, Mod, Player, SecondaryStat, Unit
from ..names import display_name
from .base import DataSource

# Comlink unitStatId -> (canonical name, is_percent).
COMLINK_STAT: dict[int, tuple[str, bool]] = {
    1: ("Health", False),
    5: ("Speed", False),
    16: ("Critical Damage", True),
    17: ("Potency", True),
    18: ("Tenacity", True),
    28: ("Protection", False),
    41: ("Offense", False),
    42: ("Defense", False),
    48: ("Offense", True),
    49: ("Defense", True),
    52: ("Accuracy", True),
    53: ("Critical Chance", True),
    54: ("Critical Avoidance", True),
    55: ("Health", True),
    56: ("Protection", True),
}

# Mod set enum used inside the mod definitionId prefix.
COMLINK_SET: dict[int, str] = {
    1: "Health",
    2: "Offense",
    3: "Defense",
    4: "Speed",
    5: "Critical Chance",
    6: "Critical Damage",
    7: "Potency",
    8: "Tenacity",
}


def _stat_human_value(inner: dict[str, Any], is_percent: bool) -> float:
    """Convert a Comlink stat's scaled integer into its human value.

    Comlink stores stat magnitudes as `unscaledDecimalValue` scaled by 1e8, e.g.
    a +30 speed arrow is "3000000000" (3000000000 / 1e8 == 30). For percent
    stats that quotient is a fraction (0.01936), so it's multiplied by 100 to
    get percent points (1.936%). `statValueDecimal` (scaled by 1e4) is the
    fallback if the unscaled value is absent.
    """
    raw = inner.get("unscaledDecimalValue")
    if raw is not None:
        base = _to_float(raw) / 1e8
    else:
        base = _to_float(inner.get("statValueDecimal")) / 1e4
    return base * 100 if is_percent else base


def _to_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _parse_stat(stat: dict[str, Any]) -> SecondaryStat | None:
    inner = stat.get("stat") if isinstance(stat.get("stat"), dict) else stat
    stat_id = int(inner.get("unitStatId") or inner.get("unitStat") or 0)
    if stat_id not in COMLINK_STAT:
        return None
    name, is_percent = COMLINK_STAT[stat_id]
    value = round(_stat_human_value(inner, is_percent), 2)
    rolls = int(stat.get("statRolls") or 1)
    return SecondaryStat(name=name, value=value, is_percent=is_percent, rolls=rolls)


def _parse_mod(raw: dict[str, Any]) -> Mod | None:
    def_id = str(raw.get("definitionId") or "")
    # definitionId digits encode set (1st), rarity (2nd), slot (3rd). Best-effort.
    set_id = int(def_id[0]) if len(def_id) >= 1 and def_id[0].isdigit() else 0
    rarity = int(def_id[1]) if len(def_id) >= 2 and def_id[1].isdigit() else 0
    slot = int(def_id[2]) if len(def_id) >= 3 and def_id[2].isdigit() else 0
    primary = _parse_stat(raw.get("primaryStat") or {})
    secondaries = [s for s in (_parse_stat(x) for x in (raw.get("secondaryStat") or [])) if s]
    return Mod(
        slot=slot,
        set_name=COMLINK_SET.get(set_id, f"Set{set_id}"),
        rarity=rarity,
        level=int(raw.get("level") or 0),
        tier=int(raw.get("tier") or 0),
        primary_name=primary.name if primary else "",
        primary_value=primary.value if primary else 0.0,
        secondaries=secondaries,
    )


# Squad Arena's pvpProfile tab. It was tab 1 until a late-2026 game update moved
# it to tab 4 (Fleet stayed on 2); both are accepted so older payloads still parse.
SQUAD_ARENA_TABS = frozenset({1, 4})


def _parse_pvp(data: dict[str, Any], id_to_base: dict[str, str]) -> tuple[int | None, int | None, list[str]]:
    """Pull Squad + Fleet arena ranks and the set Squad-Arena defense team.

    `pvpProfile` is a small list of tabs: Squad Arena (see SQUAD_ARENA_TABS) and
    tab 2 == Fleet Arena. Each carries the player's current `rank` and the `squad` they've set
    on defense, whose cells reference roster units by instance id (not base id),
    so we translate through `id_to_base`.
    """
    squad_rank: int | None = None
    fleet_rank: int | None = None
    defense: list[str] = []
    for tab in data.get("pvpProfile") or []:
        if not isinstance(tab, dict):
            continue
        tab_id = int(tab.get("tab") or 0)
        rank = tab.get("rank")
        rank = int(rank) if rank is not None else None
        if tab_id in SQUAD_ARENA_TABS:
            squad_rank = rank
            cells = ((tab.get("squad") or {}).get("cell")) or []
            ordered = sorted(cells, key=lambda c: int(c.get("cellIndex") or 0))
            defense = [b for b in (id_to_base.get(str(c.get("unitId"))) for c in ordered) if b]
        elif tab_id == 2:
            fleet_rank = rank
    return squad_rank, fleet_rank, defense


def _parse_unit(raw: dict[str, Any]) -> Unit | None:
    def_id = str(raw.get("definitionId") or "")
    base_id = def_id.split(":", 1)[0] if def_id else ""
    if not base_id:
        return None
    relic = raw.get("relic") or {}
    relic_tier = int(relic.get("currentTier") or 0)
    mods = [m for m in (_parse_mod(m) for m in (raw.get("equippedStatMod") or [])) if m]
    skills = {
        str(s.get("id")): int(s.get("tier") or 0)
        for s in (raw.get("skill") or [])
        if s.get("id")
    }
    return Unit(
        base_id=base_id,
        name=display_name(base_id),
        stars=int(raw.get("currentRarity") or 0),
        level=int(raw.get("currentLevel") or 0),
        gear_level=int(raw.get("currentTier") or 0),
        relic_level=max(0, relic_tier - 2),
        power=0,
        mods=mods,
        skills=skills,
    )


def _parse_guild(data: dict[str, Any]) -> Guild:
    gd = data.get("guild") or {}
    profile = gd.get("profile") or {}

    members: list[GuildMember] = []
    for m in gd.get("member") or []:
        members.append(
            GuildMember(
                player_id=str(m.get("playerId") or ""),
                name=str(m.get("playerName") or ""),
                galactic_power=int(_to_float(m.get("galacticPower"))),
                char_gp=int(_to_float(m.get("characterGalacticPower"))),
                ship_gp=int(_to_float(m.get("shipGalacticPower"))),
                level=int(m.get("playerLevel") or 0),
                last_active_ms=int(_to_float(m.get("lastActivityTime"))),
                league_id=str(m.get("leagueId") or ""),
            )
        )

    # Raids the guild runs come from its launch configs (single + auto).
    active: list[str] = []
    for cfg_key in ("singleLaunchConfig", "autoLaunchConfig"):
        rid = (profile.get(cfg_key) or {}).get("raidId")
        if rid and rid not in active:
            active.append(str(rid))

    recent_id = ""
    recent_total = 0
    recent_scores: dict[str, int] = {}
    recent = gd.get("recentRaidResult") or []
    if recent:
        rr = recent[0]
        recent_id = str(rr.get("raidId") or "")
        for rm in rr.get("raidMember") or []:
            pid = str(rm.get("playerId") or "")
            if pid:
                recent_scores[pid] = int(_to_float(rm.get("memberProgress")))
        summary = gd.get("lastRaidPointsSummary")
        total = 0
        if isinstance(summary, dict):
            total = int(_to_float(summary.get("totalPoints")))
        elif isinstance(summary, list):
            for entry in summary:
                if isinstance(entry, dict) and entry.get("totalPoints"):
                    total = int(_to_float(entry.get("totalPoints")))
                    break
        recent_total = total or sum(recent_scores.values())

    # The guild's Territory Battle — a live/running status takes priority over a
    # merely most-recent result (only a running TB exposes live platoon fills).
    tb_id = ""
    tb_active = False
    tb_round = 0
    tb_status_raw: dict[str, Any] = {}
    active_tb = (gd.get("territoryBattleStatus") or [])
    if active_tb and isinstance(active_tb[0], dict):
        tb_status_raw = active_tb[0]
        tb_id = str(tb_status_raw.get("definitionId") or "")
        tb_active = bool(tb_id)
        tb_round = int(
            tb_status_raw.get("currentRound")
            or tb_status_raw.get("currentPhase")
            or tb_status_raw.get("round")
            or 0
        )
    if not tb_id:
        recent_tb = gd.get("recentTerritoryBattleResult") or []
        if recent_tb and isinstance(recent_tb[0], dict):
            tb_id = str(recent_tb[0].get("definitionId") or "")

    return Guild(
        id=str(profile.get("id") or ""),
        name=str(profile.get("name") or ""),
        galactic_power=int(_to_float(profile.get("guildGalacticPower"))),
        member_count=int(profile.get("memberCount") or len(members)),
        members=members,
        active_raids=active,
        recent_raid_id=recent_id,
        recent_raid_total=recent_total,
        recent_raid_scores=recent_scores,
        tb_id=tb_id,
        tb_active=tb_active,
        tb_round=tb_round,
        tb_status_raw=tb_status_raw,
    )


class ComlinkSource(DataSource):
    name = "comlink"

    def __init__(self, base_url: str = "http://localhost:3000", timeout: float = 60.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def get_player(self, ally_code: str) -> Player:
        url = f"{self.base_url}/player"
        body = {"payload": {"allyCode": str(ally_code)}, "enums": False}
        resp = httpx.post(url, json=body, timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()
        roster = data.get("rosterUnit") or data.get("roster") or []
        units = [u for u in (_parse_unit(r) for r in roster) if u]
        # instance id -> base id, for translating PvP squad-cell references.
        id_to_base = {
            str(r.get("id")): str(r.get("definitionId") or "").split(":", 1)[0]
            for r in roster
            if r.get("id")
        }
        squad_rank, fleet_rank, defense = _parse_pvp(data, id_to_base)
        name = (data.get("name") or data.get("playerName") or "Unknown")
        rating = data.get("playerRating") or {}
        skill = (rating.get("playerSkillRating") or {}).get("skillRating")
        rank_status = rating.get("playerRankStatus") or {}
        # Total account GP lives in the profile stats (char GP + ship GP combined).
        galactic_power = 0
        for st in data.get("profileStat") or []:
            if st.get("nameKey") == "STAT_GALACTIC_POWER_ACQUIRED_NAME":
                galactic_power = int(st.get("value") or 0)
                break
        return Player(
            name=str(name),
            ally_code=str(ally_code),
            units=units,
            squad_arena_rank=squad_rank,
            fleet_arena_rank=fleet_rank,
            arena_defense_squad=defense,
            player_id=str(data.get("playerId") or ""),
            guild_id=str(data.get("guildId") or ""),
            guild_name=str(data.get("guildName") or ""),
            gac_league=str(rank_status.get("leagueId") or ""),
            gac_division=int(rank_status.get("divisionId") or 0),
            gac_skill_rating=int(skill or 0),
            galactic_power=galactic_power,
        )

    def get_guild(self, guild_id: str) -> Guild:
        url = f"{self.base_url}/guild"
        body = {
            "payload": {"guildId": str(guild_id), "includeRecentGuildActivityInfo": True},
            "enums": False,
        }
        resp = httpx.post(url, json=body, timeout=self.timeout)
        resp.raise_for_status()
        return _parse_guild(resp.json())
