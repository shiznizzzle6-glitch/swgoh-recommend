"""Recommendation engines."""
from __future__ import annotations

from .counter_squads import CounterSquad, SquadMember, build_counter_squads
from .counters import (
    CounterReport,
    CounterStep,
    ToolAdvice,
    ToolBearer,
    analyze_counters,
    search_abilities,
)
from .defense import DefenseReport, DefenseTeam, WallUnit, analyze_defense
from .energy import EnergyReport, FarmTarget, analyze_energy
from .gear import GearReport, GearTarget, analyze_gear
from .guild import (
    ClassicTb,
    ClassicTbReport,
    GuildReport,
    GuildStanding,
    RaidStanding,
    TbFactionDepth,
    TbReport,
    analyze_guild,
)
from .fleet import FleetReport, analyze_fleet
from .mods import ModReport, UnitModReport, analyze_roster, load_priority_config
from .plan import Highlight, PlanCategory, PlanItem, TonightBoard, build_tonight_board
from .relics import RelicReport, RelicTarget, analyze_relics
from .rote import RoteReport, analyze_rote
from .slicing import SliceCandidate, SliceReport, analyze_slicing
from .squads import SquadReport, analyze_squads
from .zetas import AbilityTarget, ZetaReport, analyze_zetas

__all__ = [
    "ModReport",
    "UnitModReport",
    "analyze_roster",
    "load_priority_config",
    "FleetReport",
    "analyze_fleet",
    "SquadReport",
    "analyze_squads",
    "DefenseReport",
    "DefenseTeam",
    "WallUnit",
    "analyze_defense",
    "EnergyReport",
    "FarmTarget",
    "analyze_energy",
    "GearReport",
    "GearTarget",
    "analyze_gear",
    "GuildReport",
    "GuildStanding",
    "RaidStanding",
    "TbReport",
    "ClassicTb",
    "ClassicTbReport",
    "TbFactionDepth",
    "analyze_guild",
    "RelicReport",
    "RelicTarget",
    "analyze_relics",
    "RoteReport",
    "analyze_rote",
    "SliceReport",
    "SliceCandidate",
    "analyze_slicing",
    "AbilityTarget",
    "ZetaReport",
    "analyze_zetas",
    "TonightBoard",
    "PlanCategory",
    "PlanItem",
    "Highlight",
    "build_tonight_board",
    "CounterReport",
    "CounterStep",
    "ToolAdvice",
    "ToolBearer",
    "analyze_counters",
    "search_abilities",
    "CounterSquad",
    "SquadMember",
    "build_counter_squads",
]
