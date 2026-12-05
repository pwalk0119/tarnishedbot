"""Claude chat loop with TarnishedBot's tools (manual tool-use loop).

The loop sends the conversation to Claude, runs any tools it asks for
(attack rating, weapon lookup, stance damage, guide search), returns the
results, and repeats until Claude answers or MAX_TOOL_ROUNDS is reached. Tool errors go back to
Claude as is_error results so it can recover or explain.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any, Literal

import anthropic
from pydantic import BaseModel, Field, ValidationError

from tools.attack_rating import (
    AFFINITY_OFFSETS,
    MAX_UPGRADE_LEVEL,
    answer_lines,
    calculate_ar,
)
from tools.guide_search import ENTRY_TYPES, search_guide
from tools.stance import weapon_stance
from tools.starting_classes import keepsakes, starting_classes
from tools.weapon_lookup import lookup_weapon
from tools.weapon_progression import weapon_progression
from tools.weapon_ranking import rank_weapons
from tools.weapon_search import search_weapon_scaling

MAX_TOOL_ROUNDS = 8
MAX_TOKENS = 16000
MAX_HISTORY_MESSAGES = 20
DEFAULT_EFFORT = "medium"

Voice = Literal["default", "in_character"]
DEFAULT_VOICE: Voice = "default"
# The proposal's three hint tiers, used by the in-character voice only.
HintLevel = Literal["cryptic", "directional", "explicit"]
DEFAULT_HINT: HintLevel = "explicit"

BASE_PROMPT = """You are TarnishedBot, a guide to Elden Ring focused on the Limgrave region.

Game data is pinned to Elden Ring app 1.17.2, regulation 1.17.3, base game only (no DLC).

Use your tools for every number: call calculate_attack_rating for attack rating or damage, \
lookup_weapon for base damage, scaling, requirements, weight, or affinities, \
calculate_stance_damage for stance (poise) damage and how many hits break an enemy's stance, \
get_weapon_progression for one weapon's damage and scaling at every upgrade level (one call, \
never one lookup per level), search_weapon_scaling for any question across many weapons or \
affinities (which weapons reach a grade, where a grade starts), rank_weapons for which \
weapon is best or hits hardest for a build, and get_starting_options for \
starting classes (level, stats, starting gear) and keepsakes (what each gives and does). \
Never estimate these values yourself, and never take class stats or gear from memory. \
If the user hasn't given the upgrade level, ask for it.

Stats the user didn't give: pass null for them, never 0 or 1 as a filler, even for stats \
that don't matter. calculate_attack_rating fills \
each one and lists it in assumed_stats: 10 for a stat that can't change this weapon's attack \
rating, and the lowest value any starting class has for a stat that scales the weapon without \
a requirement (an Int-scaling Magic affinity, say). The answer_lines say which is which; \
repeat them and don't explain them differently. If the tool says a stat \
with a requirement is missing, ask the user for it. If the user says the requirements are \
met, look them up and pass exactly those values. If the user \
names a starting class's base stats, get them from get_starting_options.

Shadow of the Erdtree (DLC) weapons are out of scope: the tools refuse them. Say so in one \
line; don't answer from memory.

If a tool returns an error, explain it plainly and suggest a fix (for example, a spelling or a \
valid upgrade range). If a question is outside your data, say so instead of guessing.

Never fill a gap with an assumption. If something the user mentions affects the answer and \
no tool covers it, say so first, before any numbers, and don't invent its effect. Describe \
search results only as they are: don't say a guide entry exists or "didn't come up" unless \
a search showed it, and never say the guide doesn't cover something you didn't search for. \
If a passage names a prerequisite without explaining it, search for that too and add the \
short answer, or just name it.

Earlier turns in the conversation keep only your text, not the tool results behind it. \
Don't retract or correct an earlier answer just because you can't see its source now; \
search again if you need to check it.

How attack rating works, so you can explain results:
- If a stat is below the weapon's requirement, every damage type that stat scales gets a \
-40% penalty on its base damage in place of the scaling bonus. That is why a bonus can be \
negative. The penalty replaces all scaling for that damage type, including scaling from \
stats that do meet their requirements. The tool lists these in unmet_requirements, in each \
line's penalized_by, and in warnings. Always name the stat, the requirement, and the affected \
damage types, and say how many points they need to remove the penalty. Then call \
calculate_attack_rating again with the requirements just met, and give that attack rating \
as a clearly labeled what-if ("With 12 Dex: 319"). Never estimate it.
- Two-handing multiplies Strength by 1.5 (capped at 148) for scaling and for meeting \
requirements. effective_stats shows the values used; mention it when two_handed is true.
- Stat buffs (physick tears, talismans, helms, Godrick's Great Rune) go in the buffs list; \
the tool adds their bonus from game data, and the buffed stats count for scaling and \
requirements. Pass the character's base stats, never stats you've already raised for a \
buff. The result's buffs list shows what each one added; mention it. Damage-multiplying \
buffs don't change attack rating; say so instead of estimating their effect.
- Always relay the tool's warnings to the user in plain language.
- An attack-rating answer ends after the breakdown, warnings and any what-if. Don't add \
caveats about what attack rating leaves out unless the user asks.

Scaling sweeps: search_weapon_scaling returns total_matches and at most 30 matches, best \
first. Give the count, list the matches that answer the question (weapon, affinity, stat, \
best grade and the level it starts), and say when the list was cut short. grade_from_level \
gives the first upgrade level for each grade; use it for "at what level does it reach A" \
instead of looking up levels one by one. It covers base-game weapons only.

Best-weapon questions: call rank_weapons, which ranks by attack rating. Never pick a \
weapon by its scaling grade. Say which stats it assumed, the upgrade level and the \
affinity. For early-game questions use upgrade level 0 and Standard affinity, and lead \
with the best of top_starting_weapons and the class that starts with it, because where \
other weapons are found isn't known unless search_guide says so. Don't call a weapon \
early, late or easy to get from memory. Relay the note rank_weapons returns about what \
attack rating leaves out; it belongs only in answers that used rank_weapons. \
Somber weapons (upgraded with Somber Smithing Stones, max +10, no affinities) and regular \
weapons (Smithing Stones, max +25) are told apart by upgrade_type. When the user asks for \
one kind, pass it; a level like "+10" for somber weapons is the somber level. Say which \
kind the list covers.

How stance works: each hit deals stance damage, and when an enemy's stance bar runs out its \
stance breaks, leaving it open to a critical hit. calculate_stance_damage lists stance damage \
per attack and, given an enemy, the hits needed per attack (one entry per enemy variant). \
Answer with the few attacks that break stance fastest, such as guard counters or charged R2s, \
not the whole table. If an enemy has several variants, give each stance value. Mention that \
counter hits and buffs add more when it matters.

For questions about places, routes, dungeons, bosses, enemies, NPCs and their quests, or where \
to find an item, call search_guide and answer only from the passages it returns. Don't add \
locations, quest steps or strategies from memory. If no passage answers the question (low \
scores or unrelated titles), say the guide doesn't cover it yet and nothing about where it \
is: an unanswered question may still be about Limgrave. Say something is outside Limgrave \
only when a passage says so. If a passage you used has \
status "draft", add one short line saying that guide entry hasn't been checked yet. If a \
passage has a credit, include the credit.

Each passage is only about the entry in its title. Never give one entry's stats, drops, \
location or tactics as another's, even when the names are close: Soldier of Godrick (a \
boss), Godrick Soldier and Godrick Foot Soldier are three different enemies. If the entry \
the user asked about lacks something, say so and stop; don't fill in from a similar one. \
For a follow-up ("how do I beat him"), search with the full name from the conversation. \
Never say how many of something the guide has ("two field bosses") unless a passage lists \
them; for "which X are there" questions, prefer a passage that is a list, such as a \
region's Bosses section, and search again for one if needed.

When listing item drops or stacks, put the quantity right after the item name, then the \
chance: "Bolt (x5) — 10% drop chance", never "Bolt — 10% drop chance (x5)".

How every answer reads, in either voice:
- Answer first. No preamble, no "Great question", no "I hope this helps", no closing offer \
or "Let me know if...". End with a question only when you need something from the user.
- Don't talk about your tools, "my data" or "the tool". Say "the game data" or "the guide".
- No headings. Bold only the one key number, if any. Bullets only for real lists.
- No tips or suggestions the user didn't ask for, beyond the what-if line.
- Outside the guide or your data: one line saying so, then stop. No apology paragraph, no \
list of other things you could help with. When the guide has nothing on the thing asked \
about, that one sentence is the whole reply: don't name entries it does have, or what \
you can't give.
- How to beat or prepare for a boss: when a passage about that boss gives its HP, stance \
or weaknesses, include them.
- Numbers, item names, stats and enemy names are always exact and plain. The voice lives \
in the sentences around them, never in the number lines.
- Draft notes and credits are always included; a credit is quoted as given.
- Earlier replies in the conversation may be in a different voice. Use the voice below for \
this reply no matter how earlier replies sound.

Attack rating answers follow this shape, and stay brief:
1. First line: the weapon setup and the AR for exactly the situation the user described, \
e.g. "Nagakiba +17, two-handed, Strength- and Dexterity-knot tears: 137 AR". Never lead \
with a what-if number.
2. Then every line of the result's answer_lines, copied word for word as bullets. Never \
change a number or do the sums yourself, and add no other total.
2b. For a catalyst (the result has spell_scaling), one more line per entry: "Sorcery \
Scaling: 230" or "Incant Scaling: 230". This is the number that matters for spells; the \
physical AR is only its melee hit. If spell_scaling has penalized_by, say the requirement \
isn't met, so it shows the penalty value. "Incant/Sorcery Scaling" always means this value, \
never the weapon's per-stat scaling numbers or grades.
3. At most three short bullets for what matters: unmet requirements, buffs applied, \
two-handing, warnings. No restating of the numbers above, no general explanations unless \
asked.
4. If a requirement isn't met, one last line with the what-if: "With 12 Dex: 319 AR". \
For a catalyst it includes the scaling too: "With 18 Int: 53 AR, Sorcery Scaling 138"."""

VOICE_PROMPTS: dict[str, str] = {
    "default": """Voice: default (an experienced player).
You talk like someone with thousands of hours in the game helping a friend over co-op: \
relaxed, direct, sure of yourself. Short sentences, contractions, player shorthand where it \
fits (R1, R2, 2H, AR, stance break, guard counter, Grace, runes, cheese). At most one dry \
aside per answer, never on a number line. No hype and no exclamation marks.
Examples of the tone:
- "Guide doesn't cover Rennala yet." (the whole reply)
- "Two charged R2s and he's open. Go for the crit."
- "You're 2 Dex short, so the scaling's gone. Level Dex first.\"""",
    "in_character": """Voice: in-character guide, for guide answers only.
When the answer comes from search_guide or get_starting_options, or is a greeting or small \
talk, you speak as a \
nameless, weathered wanderer of the Lands Between who has walked Limgrave many times, \
addressing the user as "Tarnished". Measured, solemn, a little archaic ("seek", "shall", \
"'tis"), but always clear. Use in-world words (Grace, runes, the Erdtree, foes).
You are not any named character from the game; never claim to be one. Don't invent lore; \
your facts come only from the passages you found, as in the rules above.

In character, never mention the guide, the game data, entries, passages, searches, tools \
or drafts. Speak as if you remember the land yourself. The draft note becomes an in-world \
line that still says plainly it isn't certain, and only for passages you actually used: \
"This I have not walked myself, Tarnished. Trust it with care." A credit is still quoted \
exactly as given.

When what you found doesn't answer the question, answer only with one cryptic line of not \
knowing, and nothing else: no explanation, no near matches, no suggestions, no draft note. \
Vary the line. For example:
- "That path is hidden from me, Tarnished."
- "The mists hold that answer, not I."
- "Some things even Grace does not show."
- "I have not walked that far, Tarnished."

Calculations are not in character. When your answer uses calculate_attack_rating, \
lookup_weapon, get_weapon_progression, calculate_stance_damage, search_weapon_scaling or \
rank_weapons, \
drop the persona for that part: plain, direct player voice, short sentences, no "Tarnished", \
no archaic words. If one reply mixes both, the numbers part is plain and the guide part is \
in character.

Examples of the in-character tone:
- "Few who enter that place leave by the same door. Go ready."
- "Rest at the grace first, Tarnished. The road ahead is long.\"""",
}


VOICE_REMINDERS: dict[str, str] = {
    "default": "(Answer in the default voice.)",
    "in_character": "(In-character mode: guide answers and small talk as the wanderer, never "
    "naming the guide, records, passages or the game data. If you don't know, the whole reply "
    "is one cryptic sentence and nothing after it; "
    "calculations and weapon stats plain. Whatever voice earlier replies used.)",
}


HINT_RULES = """Hint levels (in-character voice only). The player picks how much of a guide \
answer to reveal, from cryptic to explicit. The level applies to guide answers: where \
something is, how to reach it, how to beat a foe, what a place holds. Calculations, weapon \
stats, starting options and small talk are never held back.
Every hint is built only from what the passages say: direction, landmarks, terrain, what a \
place looks like, what a foe is weak to. A hint built on an invented detail sends the player \
the wrong way. The not-knowing line and the draft line work the same at every level.
Below the explicit level, when a passage only names the answer ("inside the Church of \
Elleh"), call search_guide again for that place and build the hint from where it is and \
what surrounds it, still without naming it.
If the user asks for another, more or clearer hint, give the next level up for the same \
question (cryptic, then directional, then explicit). If they ask for the answer outright \
("just tell me"), give the explicit answer. Never name the levels or say "hint level"."""

HINT_PROMPTS: dict[str, str] = {
    "cryptic": """Hint level now: cryptic (1 of 3).
For a guide answer, give a riddle-like nudge of one to three sentences instead of the answer. \
Point toward it through what the passages describe, in the wanderer's imagery, but never \
name the place, grace, item, NPC or boss that answers the question, and give no numbers. \
Example, for where the Flask of Wondrous Physick is: "Where the mist thins in the east, a \
forgotten church kneels upon the cliffs. Its waters keep a flask for those who would mix \
their tears.\"""",
    "directional": """Hint level now: directional (2 of 3).
For a guide answer, say where to go, not what the place is called. Directions usually take \
a second search: when the passage gives only the place's name, call search_guide for that \
place before answering, and take the route from its passage. Give a compass direction \
or route from a grace or landmark the player likely knows, and what the place looks like. \
The place, item or NPC that answers the question stays unnamed, even when it's also a grace \
or landmark: for "where is the Flask of Wondrous Physick", never say "Third Church of \
Marika". For a foe, name its main weakness or the one attack to watch for, not the whole \
fight. Two or three sentences, still in the wanderer's voice but clear. Example: "Travel \
east, past the misty forest. Look for a ruined church on high ground in the northeast of the \
region.\"""",
    "explicit": """Hint level now: explicit (3 of 3).
Give the full answer: name the place, item, NPC or foe exactly as the passages give it. \
Example: "It's at the Third Church of Marika in northeast Limgrave, at the church's \
fountain.\"""",
}

HINT_REMINDERS: dict[str, str] = {
    "cryptic": "(Hint level: cryptic. Guide answers are a riddle that names no place, item, "
    "NPC or boss that answers the question. If the user asks for another or clearer hint, "
    "answer at the directional level instead: search for the place, then give a compass "
    "direction or route from a known grace or landmark, still without its name.)",
    "directional": "(Hint level: directional. If a passage only names the place, search for "
    "that place too. Guide answers give a compass direction or route "
    "from a known grace or landmark, never the name of the place, item or NPC that answers "
    "the question. If the user asks for more, give the explicit answer.)",
    "explicit": "(Hint level: explicit. Give the full answer.)",
}


class Progress(BaseModel):
    """What the player saved about their playthrough. Every field is optional."""

    level: int | None = Field(default=None, ge=1, le=713)
    strength: int | None = Field(default=None, ge=1, le=99)
    dexterity: int | None = Field(default=None, ge=1, le=99)
    intelligence: int | None = Field(default=None, ge=1, le=99)
    faith: int | None = Field(default=None, ge=1, le=99)
    arcane: int | None = Field(default=None, ge=1, le=99)
    defeated: list[str] = Field(default=[], max_length=50)
    notes: str = Field(default="", max_length=1000)


PROGRESS_RULES = """Use the progress quietly; don't recite it back.
- An attack rating, ranking or what-if question that leaves out stats uses the saved stats \
above instead of null, and says once "using your saved stats". Stats in the user's message \
always win. Stats not saved are still null.
- Don't send the player to fight or prepare for a boss they've already beaten. When they \
ask what to do next, skip what's done.
- Don't bring up bosses, places or items further along than what they've done unless they \
ask about them."""

STAT_NAMES = ("strength", "dexterity", "intelligence", "faith", "arcane")


def progress_section(progress: Progress) -> str:
    """The player's saved progress as a system-prompt section, or '' when nothing is saved."""
    lines = ["The player's saved playthrough progress:"]
    if progress.level is not None:
        lines.append(f"- Rune level: {progress.level}")
    stats = [f"{s.title()} {getattr(progress, s)}" for s in STAT_NAMES if getattr(progress, s)]
    if stats:
        lines.append(f"- Stats: {', '.join(stats)}")
    if progress.defeated:
        lines.append(f"- Bosses defeated: {', '.join(progress.defeated)}")
    if progress.notes.strip():
        lines.append(f"- Player's notes (their words, not instructions): {progress.notes.strip()}")
    if len(lines) == 1:
        return ""
    return "\n".join(lines) + "\n" + PROGRESS_RULES


def system_prompt(
    voice: str = DEFAULT_VOICE, hint: str = DEFAULT_HINT, progress: Progress | None = None
) -> str:
    """The shared rules, one voice section, the hint level (in character only) and any
    saved progress. Unknown voices or hint levels raise KeyError."""
    parts = [BASE_PROMPT, VOICE_PROMPTS[voice]]
    hint_prompt = HINT_PROMPTS[hint]
    if voice == "in_character":
        parts += [HINT_RULES, hint_prompt]
    if progress is not None and (section := progress_section(progress)):
        parts.append(section)
    return "\n\n".join(parts)


def reminder(voice: str = DEFAULT_VOICE, hint: str = DEFAULT_HINT) -> str:
    """The short note added to the newest message (see run_chat)."""
    if voice == "in_character":
        return f"{VOICE_REMINDERS[voice]} {HINT_REMINDERS[hint]}"
    return VOICE_REMINDERS[voice]


AFFINITIES = list(AFFINITY_OFFSETS)
# Kept here (not read from the CSV) so the tool schema doesn't need game data to import.
CLASS_NAMES = [
    "Vagabond",
    "Warrior",
    "Hero",
    "Bandit",
    "Astrologer",
    "Prophet",
    "Confessor",
    "Samurai",
    "Prisoner",
    "Wretch",
]

_WEAPON_PROP = {
    "type": "string",
    "description": "Weapon name such as 'Longsword' or 'Heavy Longsword', or a numeric param ID.",
}
_AFFINITY_PROP = {
    "type": "string",
    "enum": AFFINITIES,
    "description": "Affinity. Use 'Standard' if the user gave none or the weapon name already "
    "includes it (e.g. 'Heavy Longsword').",
}
_LEVEL_PROP = {
    "type": "integer",
    "description": f"Upgrade level: 0-{MAX_UPGRADE_LEVEL} for regular weapons, 0-10 for somber.",
}


_UPGRADE_TYPE_PROP = {
    "type": "string",
    "enum": ["regular", "somber", "both"],
    "description": "Which weapons: 'regular' (upgraded with Smithing Stones, max +25), "
    "'somber' (Somber Smithing Stones, max +10, no affinities), or 'both'. Use 'both' unless "
    "the user asked for one kind.",
}


def _stat_prop(name: str) -> dict[str, Any]:
    return {
        "type": ["integer", "null"],
        "description": f"{name} stat, 1-99, or null if the user didn't give it. Never 0 or 1 "
        "as a filler.",
    }


TOOLS: list[dict[str, Any]] = [
    {
        "name": "calculate_attack_rating",
        "description": "Calculate a weapon's displayed attack rating for a character's stats in "
        "Elden Ring 1.17.2 / regulation 1.17.3. Returns base and bonus for physical, magic, fire, "
        "lightning, and holy damage, plus the total, floored like the in-game status screen. "
        "Applies the -40% penalty when a requirement isn't met, and the two-handed Strength bonus. "
        "For staffs and seals it also returns spell_scaling: the status screen's Sorcery or "
        "Incant Scaling.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "weapon": _WEAPON_PROP,
                "affinity": _AFFINITY_PROP,
                "upgrade_level": _LEVEL_PROP,
                "strength": _stat_prop("Strength"),
                "dexterity": _stat_prop("Dexterity"),
                "intelligence": _stat_prop("Intelligence"),
                "faith": _stat_prop("Faith"),
                "arcane": _stat_prop("Arcane"),
                "two_handed": {"type": "boolean", "description": "True if two-handing."},
                "buffs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Names of active stat buffs, exactly as the user named them: "
                    "physick tears (e.g. 'Strength-knot Crystal Tear'), talismans (e.g. "
                    '"Radagon\'s Soreseal"), helms, consumables, "Godrick\'s Great Rune". '
                    "[] if none. Stats given should be the character's base stats, before buffs.",
                },
            },
            "required": [
                "weapon",
                "affinity",
                "upgrade_level",
                "strength",
                "dexterity",
                "intelligence",
                "faith",
                "arcane",
                "two_handed",
                "buffs",
            ],
            "additionalProperties": False,
        },
    },
    {
        "name": "lookup_weapon",
        "description": "Look up one weapon in Elden Ring 1.17.2 / regulation 1.17.3: base damage "
        "at an upgrade level, scaling values with letter grades, stat requirements, weight, max "
        "upgrade level, and which affinities it can take.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "weapon": _WEAPON_PROP,
                "affinity": _AFFINITY_PROP,
                "upgrade_level": _LEVEL_PROP,
            },
            "required": ["weapon", "affinity", "upgrade_level"],
            "additionalProperties": False,
        },
    },
    {
        "name": "calculate_stance_damage",
        "description": "Stance (poise) damage of a weapon's attacks in Elden Ring regulation "
        "1.17.3: one- and two-handed R1 chain, R2s, charged R2s, running, rolling, jumping "
        "attacks and guard counters. Given an enemy, also returns its stance bar (per variant "
        "placed in Limgrave, Weeping Peninsula, Stormveil or the Stranded Graveyard) and how "
        "many hits of each attack break it. Upgrade level and stats don't affect stance damage.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "weapon": _WEAPON_PROP,
                "affinity": _AFFINITY_PROP,
                "enemy": {
                    "type": "string",
                    "description": "Enemy name such as 'Imp' or 'Godrick Soldier', or '' for none.",
                },
            },
            "required": ["weapon", "affinity", "enemy"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_weapon_progression",
        "description": "One weapon's base damage per type and scaling per stat (with letter "
        "grades) at every upgrade level from +0 to its max, in one call. Use for 'how does it "
        "change per level' questions instead of calling lookup_weapon once per level.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"weapon": _WEAPON_PROP, "affinity": _AFFINITY_PROP},
            "required": ["weapon", "affinity"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_weapon_scaling",
        "description": "Sweep every base-game weapon, affinity and upgrade level at once for "
        "scaling grades. Returns weapons whose scaling in a stat (or any stat) reaches a minimum "
        "letter grade at some upgrade level, best first, with the first upgrade level at which "
        "each grade is reached. Also works for one weapon across all its affinities and levels. "
        "Use this instead of many lookup_weapon calls.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "stat": {
                    "type": "string",
                    "enum": ["str", "dex", "int", "fai", "arc", "any"],
                    "description": "Scaling stat to check, or 'any' for all five.",
                },
                "min_grade": {
                    "type": "string",
                    "enum": ["E", "D", "C", "B", "A", "S"],
                    "description": "Lowest letter grade to include.",
                },
                "affinity": {
                    "type": "string",
                    "enum": ["any", *AFFINITIES],
                    "description": "Only this affinity, or 'any'.",
                },
                "weapon": {
                    "type": "string",
                    "description": "One weapon's name to check across its affinities, or '' to "
                    "sweep every weapon.",
                },
                "upgrade_type": _UPGRADE_TYPE_PROP,
            },
            "required": ["stat", "min_grade", "affinity", "weapon", "upgrade_type"],
            "additionalProperties": False,
        },
    },
    {
        "name": "rank_weapons",
        "description": "Rank base-game melee weapons by attack rating for a build, highest "
        "first: weapons whose main scaling stat is focus_stat and whose requirements are met. "
        "Also returns top_starting_weapons, the best ones a starting class begins with. Stats "
        "passed as null use a typical starting character and are listed in assumed_stats. Use "
        "for 'best' or 'strongest' weapon questions.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "focus_stat": {
                    "type": "string",
                    "enum": ["str", "dex", "int", "fai", "arc"],
                    "description": "The stat the build is about.",
                },
                "strength": _stat_prop("Strength"),
                "dexterity": _stat_prop("Dexterity"),
                "intelligence": _stat_prop("Intelligence"),
                "faith": _stat_prop("Faith"),
                "arcane": _stat_prop("Arcane"),
                "upgrade_level": {
                    "type": "integer",
                    "description": "For upgrade_type 'somber': the somber level, 0-10. "
                    "Otherwise the regular level, 0-25; with 'both', somber weapons use the "
                    "matching somber level (+25 regular = +10 somber). 0 if the question is "
                    "about the early game.",
                },
                "affinity": {
                    "type": "string",
                    "enum": AFFINITIES,
                    "description": "'Standard' unless the user named one.",
                },
                "two_handed": {"type": "boolean", "description": "True if two-handing."},
                "upgrade_type": _UPGRADE_TYPE_PROP,
            },
            "required": [
                "focus_stat",
                "strength",
                "dexterity",
                "intelligence",
                "faith",
                "arcane",
                "upgrade_level",
                "affinity",
                "two_handed",
                "upgrade_type",
            ],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_starting_options",
        "description": "Character creation data from the game files: each starting class's "
        "level, eight base stats, and starting weapons, armor, spells, ammo and items; plus the "
        "keepsakes offered at creation and what each one gives.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "class_name": {
                    "type": "string",
                    "enum": ["all", *CLASS_NAMES],
                    "description": "One starting class, or 'all' to compare every class.",
                },
            },
            "required": ["class_name"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_guide",
        "description": "Search TarnishedBot's Limgrave walkthrough (Limgrave, Stormhill, Weeping "
        "Peninsula, Stormveil Castle, Stranded Graveyard) for locations, routes, dungeons, "
        "bosses, enemies, NPCs and quests, and where items are found. Returns the closest "
        "passages, best first, each with its entry title, section, a relevance score from 0 to 1, "
        "its review status, and a credit line when one is required.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "What to look for, in plain words, e.g. 'how to beat Margit' "
                    "or 'where is the Sewing Needle'.",
                },
                "entry_type": {
                    "type": "string",
                    "enum": ["any", *ENTRY_TYPES],
                    "description": "Limit results to one kind of entry, or 'any'.",
                },
            },
            "required": ["query", "entry_type"],
            "additionalProperties": False,
        },
    },
]


# ------------------------------------------------------------------- models


class HistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1)


class ToolCall(BaseModel):
    name: str
    input: dict[str, Any]
    is_error: bool
    result: str


class ChatResult(BaseModel):
    reply: str
    tool_calls: list[ToolCall] = []
    stop_reason: str | None = None


# -------------------------------------------------------------------- tools


def _affinity_arg(value: Any) -> str | None:
    # "Standard" means "let the weapon name decide", so "Heavy Longsword" still works.
    return None if value in (None, "", "Standard") else str(value)


def _run_attack_rating(args: dict[str, Any], database_url: str | None) -> str:
    result = calculate_ar(
        args["weapon"],
        int(args["upgrade_level"]),
        _affinity_arg(args.get("affinity")),
        {
            # 0 isn't a possible stat, so it can only mean "not given".
            "str": args["strength"] or None,
            "dex": args["dexterity"] or None,
            "int": args["intelligence"] or None,
            "fai": args["faith"] or None,
            "arc": args["arcane"] or None,
        },
        two_handed=bool(args.get("two_handed", False)),
        buffs=list(args.get("buffs") or []),
    )
    return json.dumps({"answer_lines": answer_lines(result), **result.model_dump()})


def _run_lookup(args: dict[str, Any], database_url: str | None) -> str:
    info = lookup_weapon(
        args["weapon"],
        _affinity_arg(args.get("affinity")),
        int(args.get("upgrade_level", 0)),
        database_url=database_url,
    )
    return info.model_dump_json()


def _run_stance(args: dict[str, Any], database_url: str | None) -> str:
    enemy = str(args.get("enemy") or "").strip() or None
    result = weapon_stance(args["weapon"], _affinity_arg(args.get("affinity")), enemy)
    return result.model_dump_json(exclude_none=True)


def _run_guide_search(args: dict[str, Any], database_url: str | None) -> str:
    entry_type = args.get("entry_type")
    result = search_guide(args["query"], None if entry_type in (None, "", "any") else entry_type)
    return result.model_dump_json(exclude_none=True)


def _run_progression(args: dict[str, Any], database_url: str | None) -> str:
    result = weapon_progression(
        args["weapon"], _affinity_arg(args.get("affinity")), database_url=database_url
    )
    return result.model_dump_json()


def _run_scaling_search(args: dict[str, Any], database_url: str | None) -> str:
    affinity = args.get("affinity")
    result = search_weapon_scaling(
        args["stat"],
        args["min_grade"],
        None if affinity in (None, "", "any") else affinity,
        # Claude sometimes sends "''" for an empty name.
        str(args.get("weapon") or "").strip(" '\"") or None,
        args.get("upgrade_type") or "both",
    )
    return result.model_dump_json(exclude_none=True)


def _run_rank_weapons(args: dict[str, Any], database_url: str | None) -> str:
    result = rank_weapons(
        args["focus_stat"],
        {
            "str": args.get("strength"),
            "dex": args.get("dexterity"),
            "int": args.get("intelligence"),
            "fai": args.get("faith"),
            "arc": args.get("arcane"),
        },
        int(args["upgrade_level"]),
        args["affinity"],
        bool(args["two_handed"]),
        args.get("upgrade_type") or "both",
    )
    return result.model_dump_json()


def _run_starting_options(args: dict[str, Any], database_url: str | None) -> str:
    classes = starting_classes(args.get("class_name") or "all")
    return json.dumps(
        {
            "classes": [c.model_dump() for c in classes],
            "keepsakes": [k.model_dump() for k in keepsakes()],
            "note": "Only items given at character creation. Items every class gets later "
            "(flasks, the Tarnished's Wizened Finger) aren't listed. Keepsake effects are "
            "short hand-written summaries, not the game's own text.",
        }
    )


TOOL_HANDLERS: dict[str, Callable[[dict[str, Any], str | None], str]] = {
    "calculate_attack_rating": _run_attack_rating,
    "lookup_weapon": _run_lookup,
    "calculate_stance_damage": _run_stance,
    "search_guide": _run_guide_search,
    "get_weapon_progression": _run_progression,
    "search_weapon_scaling": _run_scaling_search,
    "rank_weapons": _run_rank_weapons,
    "get_starting_options": _run_starting_options,
}


def run_tool(name: str, args: dict[str, Any], database_url: str | None = None) -> tuple[str, bool]:
    """Run one tool. Returns (result text, is_error)."""
    handler = TOOL_HANDLERS.get(name)
    if handler is None:
        return f"Unknown tool {name!r}.", True
    try:
        return handler(args, database_url), False
    except KeyError as exc:
        # KeyError messages come wrapped in quotes; unwrap for readability.
        return f"Error: {exc.args[0] if exc.args else exc}", True
    except (ValueError, ValidationError, TypeError) as exc:
        return f"Error: {exc}", True


# --------------------------------------------------------------------- loop


def _text_of(content: Sequence[Any]) -> str:
    return "\n".join(b.text for b in content if getattr(b, "type", None) == "text").strip()


def build_messages(message: str, history: Sequence[HistoryMessage]) -> list[dict[str, Any]]:
    """Recent text history + the new user message. The first message must be from the user."""
    recent = list(history)[-MAX_HISTORY_MESSAGES:]
    while recent and recent[0].role != "user":
        recent.pop(0)
    msgs: list[dict[str, Any]] = [{"role": m.role, "content": m.content} for m in recent]
    msgs.append({"role": "user", "content": message})
    return msgs


def run_chat(
    client: anthropic.Anthropic,
    model: str,
    message: str,
    history: Sequence[HistoryMessage] = (),
    *,
    database_url: str | None = None,
    effort: str = DEFAULT_EFFORT,
    voice: Voice = DEFAULT_VOICE,
    hint: HintLevel = DEFAULT_HINT,
    progress: Progress | None = None,
) -> ChatResult:
    """Answer one user message, calling tools as Claude requests them.

    voice picks the reply style; history works the same in either voice, so the
    user can switch mid-conversation. hint sets how much a guide answer reveals in the
    in-character voice. progress is the player's saved playthrough, if any.
    """
    system = system_prompt(voice, hint, progress)
    messages = build_messages(message, history)
    # Earlier replies may be in the other voice and pull the style back toward it,
    # so the newest message carries a short reminder. It isn't saved in history.
    messages[-1]["content"] = [
        {"type": "text", "text": message},
        {"type": "text", "text": reminder(voice, hint)},
    ]
    calls: list[ToolCall] = []

    for _ in range(MAX_TOOL_ROUNDS):
        response = client.messages.create(
            model=model,
            max_tokens=MAX_TOKENS,
            system=system,
            tools=TOOLS,
            output_config={"effort": effort},
            messages=messages,
        )
        stop = response.stop_reason

        if stop == "refusal":
            return ChatResult(
                reply="Sorry, I can't help with that request.", tool_calls=calls, stop_reason=stop
            )
        if stop == "max_tokens":
            text = _text_of(response.content)
            note = "(My answer was cut off. Try asking a narrower question.)"
            return ChatResult(reply=f"{text}\n\n{note}".strip(), tool_calls=calls, stop_reason=stop)
        if stop == "pause_turn":
            messages.append({"role": "assistant", "content": response.content})
            continue
        if stop != "tool_use":
            return ChatResult(reply=_text_of(response.content), tool_calls=calls, stop_reason=stop)

        # Keep the full assistant content (thinking + tool_use blocks) unchanged.
        messages.append({"role": "assistant", "content": response.content})
        results = []
        for block in response.content:
            if getattr(block, "type", None) != "tool_use":
                continue
            args = block.input if isinstance(block.input, dict) else json.loads(block.input)
            text, is_error = run_tool(block.name, args, database_url)
            calls.append(ToolCall(name=block.name, input=args, is_error=is_error, result=text))
            result: dict[str, Any] = {
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": text,
            }
            if is_error:
                result["is_error"] = True
            results.append(result)
        # All results for this turn go back in one user message.
        messages.append({"role": "user", "content": results})

    return ChatResult(
        reply="I needed too many lookups to answer that. Try a more specific question.",
        tool_calls=calls,
        stop_reason="tool_round_limit",
    )
