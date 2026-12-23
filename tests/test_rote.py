"""Rise of the Empire roadmap: entry rules, team packing, tracking, and the page."""
from __future__ import annotations

from itertools import product

import pytest
from fastapi.testclient import TestClient

from swgoh import rote as data
from swgoh import rote_progress as progress
from swgoh.models import Player, Unit
from swgoh.recommend import rote
from swgoh.recommend.rote import analyze_rote, unit_step

CODE = "123456789"


def unit(base_id, relic=5, stars=7, gear=13):
    return Unit(base_id=base_id, name=base_id, stars=stars, level=85, gear_level=gear, relic_level=relic)


def team(*ids, full=5, failed=0, **extra):
    return {"units": list(ids), "full": full, "partial": 0, "failed": failed, **extra}


def mission(mid, teams, phase=1, kind="combat", points=200_000, min_relic=5):
    return {
        "id": mid, "phase": phase, "planet": "Corellia", "lane": "Mixed", "kind": kind, "label": mid,
        "where": "", "requires": "", "min_relic": min_relic, "min_stars": 7, "points": points,
        "full": sum(t["full"] for t in teams), "partial": 0,
        "failed": sum(t["failed"] for t in teams), "teams": teams,
    }


def player(*units):
    return Player(name="Test", ally_code=CODE, units=list(units))


# --- Entry rules ---

def test_unit_at_the_floor_is_ready():
    step = unit_step("A", unit("A"), mission("m", []))
    assert step.ready and step.todo == []


def test_six_star_relic_unit_is_not_ready():
    step = unit_step("A", unit("A", relic=7, stars=6), mission("m", []))
    assert not step.ready
    assert step.todo == ["6★ → 7★"]


def test_steps_list_stars_gear_then_relic():
    step = unit_step("A", unit("A", relic=0, stars=5, gear=11), mission("m", []))
    assert step.todo == ["5★ → 7★", "G11 → G13", "relic to R5"]


def test_ships_need_stars_only():
    fleet = mission("f", [], kind="fleet", min_relic=0)
    assert unit_step("S", unit("S", relic=0, gear=1), fleet).ready
    assert not unit_step("S", unit("S", stars=6), fleet).ready


def test_unlocks_cost_more_the_harder_they_are():
    m = mission("m", [])
    farm = unit_step("NOT_A_REAL_UNIT", None, m).effort
    journey = unit_step("DOCTORAPHRA", None, m).effort
    legend = unit_step("LORDVADER", None, m).effort
    assert farm < journey < legend


def test_only_units_the_mission_names_are_required():
    m = {**mission("m", []), "mandatory": ["A"]}
    assert unit_step("A", None, m).required
    assert not unit_step("B", None, m).required


def test_omicron_note_uses_the_games_tier_scale():
    # Comlink reports a maxed 8-tier ability as 6.
    ability = "uniqueskill_JAXXON01"
    jaxxon = unit("JAXXON")
    jaxxon.skills = {ability: 6}
    assert not rote._lacks_tb_omicron(jaxxon, "JAXXON")
    jaxxon.skills = {ability: 5}
    assert rote._lacks_tb_omicron(jaxxon, "JAXXON")


# --- Packing teams into a phase ---

def test_no_unit_is_used_twice():
    ms = [mission("m1", [team("A", "B")]), mission("m2", [team("A", "C"), team("D", "E")])]
    r = analyze_rote(player(*map(unit, "ABCDE")), missions=ms)
    m1, m2 = r.missions
    assert m1.ready_team.ids == {"A", "B"}
    assert m2.ready_team.ids == {"D", "E"}


def test_conflict_leaves_the_less_likely_mission_open():
    ms = [mission("m1", [team("A", "B", failed=20)]), mission("m2", [team("A", "C", full=30)])]
    r = analyze_rote(player(*map(unit, "ABC")), missions=ms)
    assert r.missions[0].ready_team is None
    assert r.missions[1].ready_team is not None


def test_ship_and_character_pools_do_not_block_each_other():
    ms = [mission("m1", [team("A")]), mission("f", [team("A")], kind="fleet", min_relic=0)]
    r = analyze_rote(player(unit("A")), missions=ms)
    assert r.summary.ready == 2


def test_assignment_matches_brute_force():
    import random

    rng = random.Random(7)
    for _ in range(25):
        choices = []
        for _ in range(5):
            row = []
            for _ in range(4):
                ids = rng.sample("ABCDEFGHIJ", 2)
                steps = [unit_step(i, unit(i), mission("m", [])) for i in ids]
                option = rote.TeamOption(steps, 1, 1, 0, 50, 0, 0, 0, 0)
                row.append((float(rng.randint(1, 50)), option))
            choices.append(row)
        skip = [100.0] * 5
        got = rote._assign_pool(choices, skip)
        used = [b for o in got if o for b in o.ids]
        assert len(used) == len(set(used))
        cost = sum(next(c for c, o in row if o is g) if g else 100.0 for row, g in zip(choices, got))
        best = float("inf")
        for pick in product(*[row + [(100.0, None)] for row in choices]):
            ids = [b for _, o in pick if o for b in o.ids]
            if len(ids) == len(set(ids)):
                best = min(best, sum(c for c, _ in pick))
        assert cost == best


# --- Priorities ---

def test_cheapest_gain_comes_first_and_unlocks_come_last():
    ms = [
        mission("locked", [team("NOPE")]),
        mission("far", [team("B")]),
        mission("near", [team("A")]),
    ]
    r = analyze_rote(player(unit("A", relic=4), unit("B", relic=0, gear=8)), missions=ms)
    assert [s.plan.id for s in r.next_builds] == ["near", "far"]
    assert [s.plan.id for s in r.long_term] == ["locked"]
    assert [s.ready_after for s in r.next_builds + r.long_term] == [1, 2, 3]


def test_mission_without_recorded_teams_is_unknown():
    r = analyze_rote(player(unit("A")), missions=[mission("m", [])])
    assert r.missions[0].status == "unknown"
    assert r.missions[0].clear_rate is None


def test_focus_moves_on_only_when_every_mission_is_won():
    ms = [mission("a", [team("A")]), mission("b", [team("B")]), mission("c", [team("A")], phase=2)]
    p = player(unit("A"), unit("B"))
    assert analyze_rote(p, wins={"a": "2026-12-22"}, missions=ms).focus_phase == 1
    done = analyze_rote(p, wins={"a": "2026-12-22", "b": "2026-12-22"}, missions=ms)
    assert (done.focus_phase, done.phase) == (2, 2)
    assert analyze_rote(p, phase=2, missions=ms).focus_phase == 1


def test_under_relic_team_gets_lower_odds():
    ms = [mission("m", [team("A", relics=[9])])]
    low = analyze_rote(player(unit("A", relic=5)), missions=ms).missions[0].ready_team
    high = analyze_rote(player(unit("A", relic=9)), missions=ms).missions[0].ready_team
    assert low.odds < high.odds and low.relic_gap == 4


# --- Bundled data ---

def test_bundled_missions_are_complete():
    ms = data.missions()
    assert len(ms) == 98
    assert {m["phase"] for m in ms} == set(rote.PHASES)
    assert len(data.mission_ids()) == len(ms)
    for m in ms:
        assert m["min_stars"] == 7
        for t in m["teams"]:
            assert t["full"] >= 1
            assert set(m["mandatory"]) <= set(t["units"])


# --- Tracking ---

def test_wins_round_trip_and_stay_per_player(tmp_path):
    progress.set_win(tmp_path, CODE, "m1", True)
    progress.set_win(tmp_path, "987654321", "m2", True)
    assert set(progress.load_wins(tmp_path, CODE)) == {"m1"}
    progress.set_win(tmp_path, CODE, "m1", False)
    assert progress.load_wins(tmp_path, CODE) == {}
    assert set(progress.load_wins(tmp_path, "987654321")) == {"m2"}


def test_damaged_wins_file_is_never_overwritten(tmp_path):
    path = tmp_path / progress.WINS_FILE
    path.write_text("{oops", encoding="utf-8")
    with pytest.raises(ValueError):
        progress.set_win(tmp_path, CODE, "m1", True)
    assert path.read_text(encoding="utf-8") == "{oops"
    assert progress.load_wins(tmp_path, CODE) == {}


def test_progress_is_recorded_only_when_it_changes(tmp_path):
    assert progress.record_progress(tmp_path, CODE, {1: 3}, {1: 90}, now=1000)
    assert not progress.record_progress(tmp_path, CODE, {1: 3}, {1: 90}, now=2000)
    assert progress.record_progress(tmp_path, CODE, {1: 4}, {1: 80}, now=3000)
    assert [s.ready for s in progress.load_progress(tmp_path, CODE)] == [{1: 3}, {1: 4}]


# --- Page ---

@pytest.fixture
def client(tmp_path, monkeypatch):
    from swgoh.config import get_settings
    from swgoh.service import SwgohService
    from swgoh.web import app as web

    monkeypatch.setenv("SWGOH_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SWGOH_CACHE_DIR", str(tmp_path / "cache"))
    clear = getattr(get_settings, "cache_clear", lambda: None)
    clear()
    roster = player(unit("GLLEIA", relic=7), unit("QIRA", stars=2, relic=0, gear=1))
    monkeypatch.setattr(SwgohService, "get_player", lambda self, code=None: roster)
    web._service.cache_clear() if hasattr(web._service, "cache_clear") else None
    yield TestClient(web.app)
    clear()
    web._service.cache_clear() if hasattr(web._service, "cache_clear") else None


def test_every_phase_renders(client):
    for phase in rote.PHASES:
        page = client.get(f"/rote?ally_code={CODE}&phase={phase}")
        assert page.status_code == 200
        assert "Holotables" in page.text


def test_page_names_the_leader_of_each_team(client):
    page = client.get(f"/rote?ally_code={CODE}&phase=1").text
    assert "<strong>Leader:</strong>" in page
    assert "<strong>Capital ship:</strong>" in page


def test_ticking_a_mission_shows_up_on_the_page(client):
    mid = data.missions()[0]["id"]
    r = client.post("/api/rote/win", json={"ally_code": CODE, "mission": mid, "won": True})
    assert r.status_code == 200 and r.json()["won_on"]
    phase1 = client.get(f"/api/rote?ally_code={CODE}&phase=1").json()
    assert phase1["phases"][0]["won"] == 1
    assert next(m for m in phase1["missions"] if m["id"] == mid)["status"] == "won"


def test_bad_ticks_are_rejected(client):
    ok = {"ally_code": CODE, "mission": data.missions()[0]["id"], "won": True}
    assert client.post("/api/rote/win", json={**ok, "mission": "nope"}).status_code == 400
    assert client.post("/api/rote/win", json={**ok, "ally_code": "12"}).status_code == 400
