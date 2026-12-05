"""Rank base-game melee weapons by attack rating for a character.

Answers "what's the best dex weapon early on?" with attack rating instead of
scaling grades: a high grade on a low base still hits for less.

Stats the user didn't give use a typical starting character, read from the ten
starting classes: the stat being built for gets the highest value any class
starts with, the others the median across classes.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from statistics import median_low

from pydantic import BaseModel

from tools.attack_rating import (
    MAX_UPGRADE_LEVEL,
    SCALING_COL,
    STATS,
    ParamTables,
    calculate_ar,
    data_dir,
    infer_affinity,
    load_tables,
    normalize_affinity,
)
from tools.starting_classes import starting_classes
from tools.weapon_search import (
    MAX_SOMBER_LEVEL,
    _family_rates,
    _weapon_ids,
    check_upgrade_type,
    upgrade_type_of,
    wanted_upgrade_type,
)

# EquipParamWeapon.wepType values left out: unarmed, bows, crossbows, ballistas,
# staffs, seals, shields and torches.
NON_MELEE_TYPES = {33, 50, 51, 53, 55, 56, 57, 61, 65, 67, 69, 87}
DEFAULT_LIMIT = 10
LONG_STAT = {
    "str": "strength",
    "dex": "dexterity",
    "int": "intelligence",
    "fai": "faith",
    "arc": "arcane",
}


class RankedWeapon(BaseModel):
    weapon: str
    affinity: str
    upgrade_level: int
    upgrade_type: str
    attack_rating: int
    # Starting classes that begin with it, so it's available from the first minute.
    starting_classes: list[str]


class WeaponRanking(BaseModel):
    focus_stat: str
    affinity: str
    upgrade_type: str
    two_handed: bool
    stats: dict[str, int]
    assumed_stats: dict[str, int]
    usable_weapons: int
    top: list[RankedWeapon]
    # Best weapons some class starts with. Where the others are found isn't in this data.
    top_starting_weapons: list[RankedWeapon]
    note: str


def typical_stats(focus: str, directory: Path | None = None) -> dict[str, int]:
    """A typical starting character building for one stat."""
    classes = starting_classes(None, directory)
    out = {}
    for stat in STATS:
        values = [c.stats[LONG_STAT[stat]] for c in classes]
        out[stat] = max(values) if stat == focus else median_low(values)
    return out


def somber_level(regular_level: int) -> int:
    """The somber level at about the same point in the game (+25 regular = +10 somber)."""
    return regular_level * MAX_SOMBER_LEVEL // MAX_UPGRADE_LEVEL


@lru_cache(maxsize=2)
def _owners(directory: str) -> dict[str, list[str]]:
    owners: dict[str, list[str]] = {}
    for c in starting_classes(None, Path(directory)):
        for name in dict.fromkeys(c.weapons):
            owners.setdefault(name, []).append(c.name)
    return owners


def _main_stat(tables: ParamTables, wid: int, rates: list[dict[str, float]], level: int) -> str:
    row = tables.weapons.loc[wid]
    values = {s: float(row[SCALING_COL[s]]) * rates[level][s] for s in STATS}
    return max(values, key=values.__getitem__) if max(values.values()) > 0 else ""


def rank_weapons(
    focus_stat: str,
    stats: dict[str, int | None] | None = None,
    upgrade_level: int = 0,
    affinity: str | None = None,
    two_handed: bool = False,
    upgrade_type: str = "both",
    *,
    limit: int = DEFAULT_LIMIT,
    directory: str | Path | None = None,
) -> WeaponRanking:
    """Highest attack rating first, among weapons whose main scaling stat is focus_stat
    and whose requirements are met.

    upgrade_type picks regular weapons (Smithing Stones), somber weapons (Somber Smithing
    Stones) or both. For 'somber', upgrade_level is the somber level (0-10). Otherwise it's
    the regular level (0-25), and in 'both' somber weapons use the matching somber level.
    """
    if focus_stat not in STATS:
        raise ValueError(f"focus_stat must be one of {', '.join(STATS)}")
    check_upgrade_type(upgrade_type)
    max_level = MAX_SOMBER_LEVEL if upgrade_type == "somber" else MAX_UPGRADE_LEVEL
    if not 0 <= upgrade_level <= max_level:
        kind = "somber" if upgrade_type == "somber" else "regular"
        raise ValueError(f"upgrade_level must be 0..{max_level} for {kind} weapons")
    wanted = normalize_affinity(affinity) if affinity else "Standard"
    if upgrade_type == "somber" and wanted != "Standard":
        raise ValueError(
            f"Somber weapons can't take an affinity, so there are no {wanted} somber weapons. "
            "Use 'Standard'."
        )
    root = Path(directory) if directory else data_dir()

    typical = typical_stats(focus_stat, root)
    given = {s: v for s, v in (stats or {}).items() if v}
    full = {**typical, **given}
    assumed = {s: v for s, v in typical.items() if s not in given}

    tables = load_tables(directory)
    families = _family_rates(str(root))
    owners = _owners(str(root))
    exists = tables.weapons.index.__contains__
    ranked: list[RankedWeapon] = []
    for wid in _weapon_ids(tables, None):
        row = tables.weapons.loc[wid]
        if int(row["wepType"]) in NON_MELEE_TYPES or infer_affinity(wid, exists) != wanted:
            continue
        rates = families.get(int(row["reinforceTypeId"]))
        if not rates:
            continue
        top_level = len(rates) - 1
        kind = upgrade_type_of(top_level)
        if not wanted_upgrade_type(kind, upgrade_type):
            continue
        if kind == "regular" or upgrade_type == "somber":
            level = min(upgrade_level, top_level)
        else:
            level = min(somber_level(upgrade_level), top_level)
        if _main_stat(tables, wid, rates, level) != focus_stat:
            continue
        ar = calculate_ar(wid, level, None, full, two_handed=two_handed, tables=tables)
        if ar.unmet_requirements:
            continue
        name = str(row["Name"])
        ranked.append(
            RankedWeapon(
                weapon=name,
                affinity=wanted,
                upgrade_level=level,
                upgrade_type=kind,
                attack_rating=ar.total,
                starting_classes=owners.get(name, []),
            )
        )

    ranked.sort(key=lambda r: (-r.attack_rating, r.weapon))
    return WeaponRanking(
        focus_stat=focus_stat,
        affinity=wanted,
        upgrade_type=upgrade_type,
        two_handed=two_handed,
        stats=full,
        assumed_stats=assumed,
        usable_weapons=len(ranked),
        top=ranked[:limit],
        top_starting_weapons=[r for r in ranked if r.starting_classes][:limit],
        note=_note(upgrade_type, wanted),
    )


def _note(upgrade_type: str, affinity: str) -> str:
    note = (
        "Melee weapons only. Attack rating ignores attack speed, reach, movesets and "
        "skills. Where a weapon is found isn't in this data, except starting class gear."
    )
    if upgrade_type == "both" and affinity != "Standard":
        note += " Somber weapons can't take an affinity, so none are in this list."
    return note


def clear_cache() -> None:
    _owners.cache_clear()
