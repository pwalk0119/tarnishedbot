"""Ranking melee weapons by attack rating."""

import json

import pytest

from backend.chat import BASE_PROMPT, run_tool
from tools.attack_rating import calculate_ar, data_available
from tools.weapon_ranking import rank_weapons, somber_level, typical_stats

pytestmark = pytest.mark.skipif(not data_available(), reason="param CSVs not found")


def test_best_starting_dex_weapon_is_the_samurais() -> None:
    r = rank_weapons("dex")
    best = r.top_starting_weapons[0]
    assert (best.weapon, best.starting_classes) == ("Uchigatana", ["Samurai"])
    assert r.assumed_stats == r.stats == typical_stats("dex")
    assert r.stats["dex"] == 16


def test_ranking_matches_the_calculator_and_is_sorted() -> None:
    stats = {"str": 20, "dex": 30, "int": 10, "fai": 10, "arc": 10}
    r = rank_weapons("dex", stats, 10)
    assert r.assumed_stats == {}
    for w in r.top[:3]:
        assert calculate_ar(w.weapon, w.upgrade_level, None, stats).total == w.attack_rating
    ratings = [w.attack_rating for w in r.top]
    assert ratings == sorted(ratings, reverse=True)


def test_no_weapon_with_unmet_requirements_dlc_or_ranged() -> None:
    r = rank_weapons("dex", limit=1000)
    names = {w.weapon for w in r.top}
    assert not names & {"Milady", "Longbow", "Finger Seal", "Hand of Malenia"}


def test_somber_levels_follow_regular_levels() -> None:
    assert [somber_level(n) for n in (0, 10, 25)] == [0, 4, 10]


def test_bad_inputs() -> None:
    with pytest.raises(ValueError, match="focus_stat"):
        rank_weapons("vigor")
    with pytest.raises(ValueError, match="upgrade_level"):
        rank_weapons("dex", upgrade_level=26)


def test_run_tool_rank_weapons() -> None:
    stats = dict.fromkeys(["strength", "dexterity", "intelligence", "faith", "arcane"])
    args = {"focus_stat": "str", "upgrade_level": 0, "affinity": "Standard", "two_handed": False}
    out, is_error = run_tool("rank_weapons", {**stats, **args})
    assert not is_error
    assert json.loads(out)["top"]


def test_ranking_note_carries_the_attack_rating_caveat() -> None:
    # The prompt tells Claude to relay this note instead of spelling the caveat out itself,
    # so attack-rating answers don't pick the line up (see results/speed-line-before).
    note = rank_weapons("str").note
    assert "ignores attack speed, reach, movesets and skills" in note
    assert "speed" not in BASE_PROMPT


def test_empty_weapon_name_in_quotes_means_every_weapon() -> None:
    args = {"stat": "dex", "min_grade": "S", "affinity": "any", "weapon": "''"}
    out, is_error = run_tool("search_weapon_scaling", args)
    assert not is_error
    assert json.loads(out)["total_matches"] > 1


def test_zero_stats_count_as_not_given() -> None:
    args = {
        "weapon": "Estoc",
        "affinity": "Standard",
        "upgrade_level": 21,
        "strength": 11,
        "dexterity": 13,
        "intelligence": 0,
        "faith": 0,
        "arcane": None,
        "two_handed": False,
        "buffs": [],
    }
    out, is_error = run_tool("calculate_attack_rating", args)
    assert not is_error
    assert json.loads(out)["assumed_stats"] == {"int": 10, "fai": 10, "arc": 10}
