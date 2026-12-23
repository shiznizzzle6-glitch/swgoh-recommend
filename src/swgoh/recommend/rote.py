"""Rise of the Empire roadmap: which teams to build to win every mission, in order.

A Territory Battle phase is a *packing* problem, not a list of best squads: every
mission needs its own team and no unit can be used twice in the phase. So the
planner picks one proven team per mission such that they don't share units, for
the least total work — then tells you which of those to build first.

Three things are kept deliberately separate:

- **Can enter** is a fact: the game's star and relic floors, checked on your roster.
- **Effort** is a rough, documented estimate of how much farming is left. It ranks
  options against each other; it is not a material count.
- **Odds** start from recorded clear rates, then drop when your relics are below
  what those winners were running.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations

from ..abilities import ability_defs, is_omicron_learned
from ..ability_text import abilities_of
from ..factions import has_faction
from ..models import Player, Unit
from ..names import display_name
from ..rote import journey_units
from ..rote import missions as bundled_missions
from .zetas import COMLINK_TIER_OFFSET

PHASES = (1, 2, 3, 4, 5, 6)

# --- Effort: relative cost of each step. Later gear and relic levels cost far
# more than early ones, and an unlock is a project of its own. ---
STAR_EFFORT = 4
GEAR_EFFORT = {9: 1, 10: 1, 11: 2, 12: 3, 13: 5}  # cost of REACHING that tier
LOW_GEAR_EFFORT = 0.5
RELIC_EFFORT = {1: 1, 2: 1, 3: 2, 4: 3, 5: 4, 6: 6, 7: 9, 8: 14, 9: 20}
UNLOCK_EFFORT = 60
JOURNEY_EFFORT = 150  # Journey Guide quests need a squad of specific relic units
LEGEND_EFFORT = 300  # Galactic Legends need a whole roster of other units first

# Units that keep winning in later phases are a better investment, so work spent on
# them is discounted by up to this much when choosing between teams.
LONGEVITY_DISCOUNT = 0.35
# How much each relic level below the winners' average shaves off the odds.
RELIC_GAP_PENALTY = 0.08
MIN_GAP_FACTOR = 0.4
# A 1-for-1 record isn't 100%: blend each team with this many "average" battles.
# Rarely-run squads get less than the mission's average, which is propped up by
# everyone's strongest teams.
PRIOR_BATTLES = 4
PRIOR_SHARE = 0.8
# Special missions pay no Territory Points; value them like a combat mission.
SPECIAL_VALUE_SHARE = 1.0

SKIP_COST = 100_000.0
SEARCH_LIMIT = 1_500


@dataclass
class UnitStep:
    """One unit a team needs, and what stands between it and the entry floor."""

    base_id: str
    name: str
    owned: bool
    is_ship: bool
    legend: bool
    stars: int
    gear_level: int
    relic_level: int
    target_relic: int
    effort: float
    todo: list[str] = field(default_factory=list)
    later_phases: list[int] = field(default_factory=list)
    required: bool = False  # the mission names this unit; no team can win without it

    @property
    def ready(self) -> bool:
        return self.effort == 0

    @property
    def now_label(self) -> str:
        if not self.owned:
            return "locked"
        if self.is_ship:
            return f"{self.stars}★"
        gear = f"R{self.relic_level}" if self.relic_level else f"G{self.gear_level}"
        return gear if self.stars >= 7 else f"{gear} {self.stars}★"


@dataclass
class TeamOption:
    units: list[UnitStep]
    full: int
    attempts: int
    auto: int
    odds: int  # percent
    effort: float
    plan_cost: float
    relic_gap: float
    winners_relic: float
    missing_omicrons: list[str] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return self.effort == 0

    @property
    def todo(self) -> list[UnitStep]:
        return [u for u in self.units if not u.ready]

    @property
    def locked(self) -> list[UnitStep]:
        return [u for u in self.units if not u.owned]

    @property
    def ids(self) -> frozenset[str]:
        return frozenset(u.base_id for u in self.units)

    @property
    def name(self) -> str:
        return self.units[0].name if self.units else ""


@dataclass
class MissionPlan:
    id: str
    phase: int
    planet: str
    lane: str
    kind: str
    label: str
    where: str
    requires: str
    min_relic: int
    points: int
    clear_rate: int | None
    battles: int
    won_on: str = ""
    ready_team: TeamOption | None = None  # what to run today, no unit reused
    build_team: TeamOption | None = None  # what to work toward
    options: list[TeamOption] = field(default_factory=list)

    @property
    def title(self) -> str:
        return f"{self.planet} · {self.label}"

    @property
    def status(self) -> str:
        if self.won_on:
            return "won"
        if self.ready_team:
            return "ready"
        if self.build_team is None:
            return "unknown"
        return "unlock" if self.build_team.locked else "build"


@dataclass
class BuildStep:
    """One team on the roadmap, in the order worth building."""

    plan: MissionPlan
    team: TeamOption
    effort: float
    gain: int  # expected value added to a phase run (specials valued like combat)
    ready_after: int  # missions covered once this and every earlier step is done
    adds_mission: bool


@dataclass
class UnitGoal:
    """One unit from the roadmap with every mission it helps win in this phase."""

    step: UnitStep
    missions: list[str] = field(default_factory=list)


@dataclass
class PhaseSummary:
    phase: int
    total: int
    won: int
    ready: int
    points_ready: int
    points_total: int
    effort: int

    @property
    def complete(self) -> bool:
        return self.total > 0 and self.won >= self.total


@dataclass
class RoteReport:
    player_name: str
    ally_code: str
    phase: int
    focus_phase: int
    phases: list[PhaseSummary]
    missions: list[MissionPlan]
    next_builds: list[BuildStep]  # units you already own
    long_term: list[BuildStep]  # needs an unlock first
    unit_goals: list[UnitGoal]

    @property
    def summary(self) -> PhaseSummary:
        return next(p for p in self.phases if p.phase == self.phase)


def _later_phases(missions: list[dict]) -> dict[str, set[int]]:
    """Unit -> phases in which it appears in a team that has cleared something."""
    index: dict[str, set[int]] = {}
    for m in missions:
        for team in m["teams"]:
            for base_id in team["units"]:
                index.setdefault(base_id, set()).add(m["phase"])
    return index


def unit_step(
    base_id: str, unit: Unit | None, mission: dict, later: list[int] | None = None
) -> UnitStep:
    """What it takes to get one unit through this mission's door."""
    is_ship = mission["kind"] == "fleet"
    legend = has_faction(base_id, "Galactic Legend")
    stars = unit.stars if unit else 0
    gear = unit.gear_level if unit else 0
    relic = unit.relic_level if unit else 0
    floor, min_stars = mission["min_relic"], mission.get("min_stars", 7)

    effort = 0.0
    todo: list[str] = []
    if unit is None:
        if legend:
            effort += LEGEND_EFFORT
            todo.append("Unlock (Galactic Legend)")
        elif base_id in journey_units():
            effort += JOURNEY_EFFORT
            todo.append("Unlock (Journey Guide)")
        else:
            effort += UNLOCK_EFFORT
            todo.append("Unlock (farm shards)")
    elif stars < min_stars:
        effort += (min_stars - stars) * STAR_EFFORT
        todo.append(f"{stars}★ → {min_stars}★")
    if not is_ship and floor:
        if gear < 13:
            effort += sum(GEAR_EFFORT.get(t, LOW_GEAR_EFFORT) for t in range(gear + 1, 14))
            todo.append(f"G{gear} → G13" if unit else "gear to G13")
        if relic < floor:
            effort += sum(RELIC_EFFORT[r] for r in range(relic + 1, floor + 1))
            todo.append(f"R{relic} → R{floor}" if relic else f"relic to R{floor}")
    return UnitStep(
        base_id=base_id,
        name=display_name(base_id),
        owned=unit is not None,
        is_ship=is_ship,
        legend=legend,
        stars=stars,
        gear_level=gear,
        relic_level=relic,
        target_relic=floor,
        effort=effort,
        todo=todo,
        later_phases=later or [],
        required=base_id in mission.get("mandatory", ()),
    )


def _lacks_tb_omicron(unit: Unit | None, base_id: str) -> bool:
    """True only when we can see a Territory Battle omicron on the kit and it isn't learned."""
    defs = ability_defs()
    wanted = [
        a["i"]
        for a in abilities_of(base_id)
        if a.get("o") and "Territory Battle" in a.get("d", "") and a.get("i") in defs
    ]
    if not wanted:
        return False  # nothing we can check, so don't raise a false alarm
    skills = unit.skills if unit else {}
    # Comlink counts tiers lower than the scale the definitions use; lift before comparing.
    return not any(
        i in skills and is_omicron_learned(defs[i], skills[i] + COMLINK_TIER_OFFSET) for i in wanted
    )


def _team_option(
    team: dict, mission: dict, roster: dict[str, Unit], phases_of: dict[str, set[int]]
) -> TeamOption:
    phase = mission["phase"]
    remaining = [p for p in PHASES if p > phase]
    steps = [
        unit_step(b, roster.get(b), mission, sorted(p for p in phases_of.get(b, ()) if p > phase))
        for b in team["units"]
    ]
    effort = sum(s.effort for s in steps)
    discounted = sum(
        s.effort * (1 - LONGEVITY_DISCOUNT * (len(s.later_phases) / len(remaining) if remaining else 0))
        for s in steps
    )

    battles = mission["full"] + mission["partial"] + mission["failed"]
    average = mission["full"] / battles if battles else 0.5
    attempts = team["full"] + team["partial"] + team["failed"]
    rate = (team["full"] + PRIOR_BATTLES * PRIOR_SHARE * average) / (attempts + PRIOR_BATTLES)

    relics = team.get("relics") or []
    gap = winners = 0.0
    if relics and any(relics):
        winners = sum(relics) / len(relics)
        gap = sum(max(0, r - max(s.relic_level, s.target_relic)) for r, s in zip(relics, steps)) / len(relics)
    odds = rate * max(MIN_GAP_FACTOR, 1 - RELIC_GAP_PENALTY * gap)

    return TeamOption(
        units=steps,
        full=team["full"],
        attempts=attempts,
        auto=team.get("auto", 0),
        odds=round(odds * 100),
        effort=round(effort, 1),
        # +3 so that between teams needing (almost) no work, the likelier one wins.
        plan_cost=(discounted + 3) / max(odds, 0.05),
        relic_gap=round(gap, 1),
        winners_relic=round(winners, 1),
        missing_omicrons=[
            display_name(b) for b in team.get("omicrons", []) if _lacks_tb_omicron(roster.get(b), b)
        ],
    )


# One candidate for a mission: (cost, bitmask of its units, the team).
_Choice = tuple[float, int, TeamOption]


def _search(
    ranked: list[list[_Choice]],
    skip: list[float],
    used: int = 0,
    limit: float = float("inf"),
) -> tuple[float, list[_Choice | None]] | None:
    """Branch and bound: the cheapest disjoint pick costing less than `limit`, if any.

    `ranked` holds each mission's options cheapest first.
    """
    n = len(ranked)
    if limit < float("inf"):
        # Usually even the cheapest free options can't beat `limit`; find out cheaply.
        bound = 0.0
        for opts, skip_cost in zip(ranked, skip):
            bound += min(skip_cost, next((c[0] for c in opts if not used & c[1]), skip_cost))
        if bound >= limit - 1e-9:
            return None
    free = [[c for c in opts if not used & c[1]] for opts in ranked]
    order = sorted(range(n), key=lambda i: len(free[i]))
    floor = [0.0] * (n + 1)
    for k in range(n - 1, -1, -1):
        i = order[k]
        floor[k] = floor[k + 1] + min(skip[i], free[i][0][0] if free[i] else skip[i])

    best_cost, best, visited = limit, None, 0
    current: list[_Choice | None] = [None] * n

    def walk(k: int, cost: float, taken: int) -> None:
        nonlocal best_cost, best, visited
        visited += 1
        if cost + floor[k] >= best_cost - 1e-9 or (visited > SEARCH_LIMIT and best is not None):
            return
        if k == n:
            best_cost, best = cost, current.copy()
            return
        i = order[k]
        for choice in free[i]:
            if not taken & choice[1]:
                current[i] = choice
                walk(k + 1, cost + choice[0], taken | choice[1])
        current[i] = None
        walk(k + 1, cost + skip[i], taken)

    walk(0, 0.0, used)
    return None if best is None else (best_cost, best)


def _assign_pool(
    choices: list[list[tuple[float, TeamOption]]], skip: list[float]
) -> list[TeamOption | None]:
    """Pick one option per mission with no shared units, for the lowest total cost.

    A short full search gives a good start; then every group of 2, 3 and 4 missions
    is re-solved around the rest until none can be improved. That gets past the
    full search's cap, where a bad early pick would otherwise stick.
    """
    result: list[TeamOption | None] = [None] * len(choices)
    live = [i for i, opts in enumerate(choices) if opts]
    if not live:
        return result
    bit: dict[str, int] = {}
    ranked: list[list[_Choice]] = []
    for i in live:
        row = []
        for cost, option in choices[i]:
            mask = 0
            for base_id in option.ids:
                mask |= bit.setdefault(base_id, 1 << len(bit))
            row.append((cost, mask, option))
        ranked.append(sorted(row, key=lambda c: c[0]))
    skips = [skip[i] for i in live]
    _, picked = _search(ranked, skips)

    size = 2
    while size <= min(4, len(ranked)):
        improved = False
        for group in combinations(range(len(ranked)), size):
            others = 0
            for i, choice in enumerate(picked):
                if choice and i not in group:
                    others |= choice[1]
            now = sum(picked[i][0] if picked[i] else skips[i] for i in group)
            found = _search([ranked[i] for i in group], [skips[i] for i in group], others, now)
            if found:
                improved = True
                for i, choice in zip(group, found[1]):
                    picked[i] = choice
        size = 2 if improved else size + 1
    for i, choice in zip(live, picked):
        result[i] = choice[2] if choice else None
    return result


def _assign(
    phase_missions: list[dict],
    choices: list[list[tuple[float, TeamOption]]],
    skip: list[float],
) -> list[TeamOption | None]:
    """Solve ships and characters separately: they never compete for a slot."""
    result: list[TeamOption | None] = [None] * len(choices)
    for fleet in (True, False):
        idx = [i for i, m in enumerate(phase_missions) if (m["kind"] == "fleet") == fleet]
        picked = _assign_pool([choices[i] for i in idx], [skip[i] for i in idx])
        for i, option in zip(idx, picked):
            result[i] = option
    return result


def _value(mission: dict, phase_missions: list[dict]) -> float:
    if mission["points"]:
        return mission["points"]
    combat = [m["points"] for m in phase_missions if m["kind"] == "combat" and m["points"]]
    return SPECIAL_VALUE_SHARE * min(combat) if combat else 1.0


def _best_today(
    phase_missions: list[dict],
    options: list[list[TeamOption]],
    built: frozenset[str] = frozenset(),
) -> list[TeamOption | None]:
    """The most expected value from teams that can enter now (or once `built` is done)."""
    values = [_value(m, phase_missions) for m in phase_missions]
    top = max(values, default=1.0)
    choices = [
        [(top - v * o.odds / 100, o) for o in opts if all(u.base_id in built for u in o.todo)]
        for v, opts in zip(values, options)
    ]
    return _assign(phase_missions, choices, [top] * len(options))


def _build_order(
    phase_missions: list[dict], plans: list[MissionPlan], all_options: list[list[TeamOption]]
) -> list[BuildStep]:
    """Sequence the roadmap teams so each one adds the most for the work it takes.

    A new team often frees your best squad for another mission, so gain is measured
    by re-planning the whole phase, not by looking at the one mission it was built for.
    """
    values = {m["id"]: _value(m, phase_missions) for m in phase_missions}

    def expected(picked: list[TeamOption | None]) -> float:
        return sum(values[m["id"]] * o.odds / 100 for m, o in zip(phase_missions, picked) if o)

    pending = [p for p in plans if p.build_team and not p.build_team.ready]
    picked = _best_today(phase_missions, all_options)
    worth, count = expected(picked), sum(1 for o in picked if o)
    built: frozenset[str] = frozenset()
    steps: list[BuildStep] = []
    while pending:
        best = None
        for plan in pending:
            work = sum(u.effort for u in plan.build_team.todo if u.base_id not in built)
            trial = built | {u.base_id for u in plan.build_team.todo}
            result = _best_today(phase_missions, all_options, trial)
            gain = expected(result) - worth
            # Teams needing an unlock wait until everything you already own is used.
            rank = (not plan.build_team.locked, gain / max(work, 1.0), -work)
            if best is None or rank > best[0]:
                best = (rank, plan, trial, result, work)
        _, plan, built, result, work = best
        pending.remove(plan)
        new_worth, new_count = expected(result), sum(1 for o in result if o)
        steps.append(
            BuildStep(
                plan=plan,
                team=plan.build_team,
                effort=round(work, 1),
                gain=max(0, round(new_worth - worth)),
                ready_after=new_count,
                adds_mission=new_count > count,
            )
        )
        worth, count = new_worth, new_count
    return steps


def _plan_phase(
    phase_missions: list[dict],
    roster: dict[str, Unit],
    phases_of: dict[str, set[int]],
    wins: dict[str, str],
) -> tuple[list[MissionPlan], list[list[TeamOption]]]:
    options = [
        [_team_option(t, m, roster, phases_of) for t in m["teams"]] for m in phase_missions
    ]
    today = _best_today(phase_missions, options)
    # Roadmap: a team for EVERY mission, for the least work.
    target = _assign(
        phase_missions,
        [[(o.plan_cost, o) for o in opts] for opts in options],
        [SKIP_COST] * len(options),
    )

    plans = []
    for m, opts, ready_team, build_team in zip(phase_missions, options, today, target):
        battles = m["full"] + m["partial"] + m["failed"]
        plans.append(
            MissionPlan(
                id=m["id"],
                phase=m["phase"],
                planet=m["planet"],
                lane=m["lane"],
                kind=m["kind"],
                label=m["label"],
                where=m["where"],
                requires=m["requires"],
                min_relic=m["min_relic"],
                points=m["points"],
                clear_rate=round(100 * m["full"] / battles) if battles else None,
                battles=battles,
                won_on=wins.get(m["id"], ""),
                ready_team=ready_team,
                build_team=build_team,
                options=sorted(opts, key=lambda o: o.plan_cost)[:4],
            )
        )
    return plans, options


def _summarize(phase: int, plans: list[MissionPlan]) -> PhaseSummary:
    return PhaseSummary(
        phase=phase,
        total=len(plans),
        won=sum(1 for p in plans if p.won_on),
        ready=sum(1 for p in plans if p.ready_team),
        points_ready=sum(p.points for p in plans if p.ready_team),
        points_total=sum(p.points for p in plans),
        effort=round(sum(p.build_team.effort for p in plans if p.build_team)),
    )


def analyze_rote(
    player: Player,
    phase: int | None = None,
    wins: dict[str, str] | None = None,
    missions: list[dict] | None = None,
) -> RoteReport:
    if missions is None:
        missions = bundled_missions()
    if not missions:
        raise ValueError("No Rise of the Empire data bundled — run scripts/refresh_rote.py.")
    wins = wins or {}
    roster = {u.base_id: u for u in player.units}
    phases_of = _later_phases(missions)

    by_phase = {p: [m for m in missions if m["phase"] == p] for p in PHASES}
    solved = {p: _plan_phase(ms, roster, phases_of, wins) for p, ms in by_phase.items() if ms}
    plans = {p: pl for p, (pl, _) in solved.items()}
    summaries = [_summarize(p, pl) for p, pl in plans.items()]
    # Work through the phases in order: focus on the first one not fully beaten.
    focus = next((s.phase for s in summaries if not s.complete), summaries[-1].phase)
    shown = phase if phase in plans else focus

    selected, options = solved[shown]
    steps = _build_order(by_phase[shown], selected, options)

    goals: dict[str, UnitGoal] = {}
    for step in steps:
        for unit in step.team.todo:
            goals.setdefault(unit.base_id, UnitGoal(unit)).missions.append(step.plan.title)

    return RoteReport(
        player_name=player.name,
        ally_code=player.ally_code,
        phase=shown,
        focus_phase=focus,
        phases=summaries,
        missions=selected,
        next_builds=[s for s in steps if not s.team.locked],
        long_term=[s for s in steps if s.team.locked],
        unit_goals=list(goals.values()),
    )
