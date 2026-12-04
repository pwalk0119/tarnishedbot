# TarnishedBot

TarnishedBot is an AI assistant for Elden Ring, scoped to the Limgrave region. It answers questions about weapons, upgrades, damage scaling, and the area itself. It uses the Claude API with tool calling, so numeric questions such as attack rating are computed from real game data instead of guessed. It's a CS-460 Software Design capstone project, due December 13, 2026.

**Architecture:** Streamlit frontend → FastAPI backend → Claude API (Anthropic SDK, tool calling), backed by SQLite + SQLAlchemy (weapon/upgrade/scaling tables) and ChromaDB (searchable guide text).

## The problem

Elden Ring never shows how its damage numbers are built. Answering a question like "is my Uchigatana +3 better than a Keen Longsword +3 at 18 Dex?" means finding wiki pages and filling in a calculator by hand. General chatbots answer instantly, but they make up numbers and mix up game versions. TarnishedBot answers in plain English, and every number in a reply is computed from the game's own data for one pinned version.

## Main features

- **Attack rating:** for any base-game weapon, upgrade level, affinity and stat spread, one- or two-handed. Each answer shows the base + bonus breakdown for every damage type.
- **Rule handling:** the game's -40% penalty for unmet stat requirements, with a what-if AR once the requirement is met. Also stat buffs (talismans, physick tears, Godrick's Great Rune) and Sorcery/Incant Scaling for staves and seals.
- **Weapon tools:**
  - base damage, scaling, requirements and weight;
  - damage and scaling at every upgrade level;
  - search across all weapons ("which reach S in Dex, and at what level?");
  - ranking by AR for a build.
- **Stance damage:** per attack, and how many hits break an enemy's stance.
- **Starting classes and keepsakes:** taken from game data.
- **Limgrave guide:** answers about places, bosses, enemies, NPCs and items, drawn from 29 written guide entries through hybrid search. Draft entries are flagged in the reply.
- **Honest gaps:** questions outside the guide or data get a one-line "not covered" reply instead of a guess. Shadow of the Erdtree (DLC) weapons are refused.
- **Two voices:** Default (terse) and In-character. You can switch mid-conversation without losing the chat.
- **Hint mode:** in the In-character voice, guide answers come at one of three levels: Cryptic (a riddle), Directional (which way to go, without the name) or Explicit (the full answer). Ask for "another hint" to go one level clearer.
- **Playthrough memory:** save your level, stats, bosses defeated and notes. Attack-rating questions that leave out stats use the saved ones, and the bot skips bosses you've already beaten.
- **Transparency:** every reply shows which tools ran and with what inputs.

## Technologies

Python 3.12, uv, FastAPI + Uvicorn, Streamlit, httpx, Pydantic, Anthropic Python SDK (Claude `claude-haiku-5-5`), SQLite + SQLAlchemy + pandas, ChromaDB, sentence-transformers (`all-MiniLM-L6-v2`), PyYAML, pytest, Ruff, GitHub Actions. Game data was extracted offline with Smithbox and WitchyBND (not needed to run the app).

## Prerequisites

- Windows, macOS or Linux, with an internet connection.
- [uv](https://docs.astral.sh/uv/). It installs Python 3.12 and every dependency.
- An [Anthropic API key](https://console.anthropic.com/) with credit. Each question is a paid API call.
- A few GB of free disk space for dependencies (PyTorch is the largest). The guide index also downloads a 90 MB embedding model the first time it's built.
- You don't need the game: the extracted game data is already in `data/processed/`.

## User interface

The app is a single chat page in the browser (http://localhost:8501):

- **Chat area:** type a question in the box at the bottom ("Ask about Limgrave..."). Replies appear as chat bubbles.
- **Tools used:** under each reply, a "Tools used (n)" expander lists every tool call with its JSON inputs, marked ok or error.
- **Voice:** a sidebar switch toggles between *Default mode* and *In-character*. The chat history is kept when you switch.
- **Hints:** shown under the voice switch when In-character is on: *Cryptic*, *Directional* or *Explicit* (the default).
- **Your playthrough:** a sidebar panel for rune level, the five damage stats (0 = not set), bosses defeated and notes. It's saved to `data/user/progress.json` (not committed) and sent with every question.
- **Errors:** if the backend or the Claude API is unreachable, the reply says so, and the question can be asked again.

There are no accounts or logins, so no test account is needed.

<!-- Screenshots: add docs/screenshots/*.png here before submission. -->

## Pinned game version

| | Version |
|---|---|
| Elden Ring app | 1.17.2 |
| Regulation (calibrations) | 1.17.3 |
| DLC | None (base game only) |

All game data and test values must come from this version.

## Project layout

```
backend/          FastAPI app (main.py, config.py)
frontend/         Streamlit chat UI (app.py)
tools/            Tools the bot can call (attack-rating calculator, etc.)
pipeline/         Data loaders (CSV -> SQLite, guide -> ChromaDB), converters, guide checker
guide/            Limgrave guide entries (Markdown), templates and coverage list
evaluation/       Evaluation questions, grader, runner and saved results
data/raw/         Local only, gitignored: Smithbox project and game extracts
data/processed/   Committed: exported CSV tables (numbers only)
data/user/        Local only, gitignored: saved playthrough progress (progress.json)
tests/            pytest suite; tests/fixtures/ for in-game check values
docs/             Design docs
```

## Setup

Requires [uv](https://docs.astral.sh/uv/). uv installs Python 3.12 automatically if needed.

```bash
uv sync
copy .env.example .env      # Windows (macOS/Linux: cp .env.example .env)
```

Then put your Anthropic API key in `.env` as `ANTHROPIC_API_KEY=...`.

Build the local SQLite database from the committed CSVs (re-run after updating `data/processed/`).
Besides one table per CSV, this builds `weapon_levels`: every base-game weapon's damage and
scaling at every upgrade level, used by the weapon progression tool:

```bash
uv run python -m pipeline.load_params
```

Build the guide search index from `guide/entries/` (re-run after editing entries). Only
`status: verified` entries are loaded; add `--include-drafts` while drafts are still being
reviewed. The first run downloads the embedding model (about 90 MB).

```bash
uv run python -m pipeline.load_guide --include-drafts
```

## Running

From the project root, in two terminals:

```bash
uv run uvicorn backend.main:app --reload
```

```bash
uv run streamlit run frontend/app.py
```

The backend serves on http://localhost:8000 (health check: `/health`, API docs: `/docs`). The frontend opens at http://localhost:8501.

## Tests and linting

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

GitHub Actions runs the same commands on every push and pull request. Tests never call the Claude API and don't download embedding models.

## Evaluation

`evaluation/questions.yaml` holds questions with expected answers and where each answer comes from (in-game check, calculator, game data, guide draft, or a behavior rule). Running it calls the Claude API, so it isn't part of CI:

```bash
uv run python -m evaluation.run --name baseline
uv run python -m evaluation.run --regrade baseline
```

The first asks every question and saves the replies and a summary in `evaluation/results/`. The second applies the current checks to saved replies without calling the API. Add `--repeat 3` to ask each question three times, or `--only <ids>` for a few. Questions marked `gap` are known weaknesses and are counted separately. A question can also set the voice, hint level and saved progress it's asked with. The checks look for key facts and tool calls only, so a pass doesn't mean every sentence in a reply is right.

The final run (`evaluation/results/final-dec4.md`) passed 183 of 183 replies: 61 questions in ten categories, three times each. The prompt was tuned on these questions, so this shows the bot does what it was tuned to do, not how it handles new ones.

`evaluation/holdout.yaml` is a held-out set: questions written after the prompt was tuned, on weapons, enemies and places the main set doesn't cover. It is graded the same way:

```bash
uv run python -m evaluation.run --questions evaluation/holdout.yaml --repeat 3 --name holdout
uv run python -m evaluation.run --questions evaluation/holdout.yaml --regrade holdout
```

Don't tune the prompt or tools against it. A question whose failure gets fixed moves to `questions.yaml`. The first run (`evaluation/results/holdout-dec3.md`) passed 100 of 102 replies. The three questions behind its issues were fixed and moved, so 31 held-out questions remain untested against any fix.

## Known limitations

- Every guide entry is still a draft, with open `[check]` markers. Catalyst scaling and stat buffs haven't been compared with the game yet.
- Attack rating only: status effects, Ashes of War, counter hits and enemy defences aren't modelled.
- Not built from the proposal: the side-by-side accuracy comparison with ChatGPT, stat-point advice beyond the what-if line, and both stretch goals (punish analyzer, React interface). Saved progress skips beaten bosses but doesn't hide every later area.
- Single user, local only. Each question is a paid API call, and replies vary between runs.

## Game data

Game data is extracted **offline** from a local copy of the game (version pinned above). Raw game files, the Smithbox project, and modding tool binaries stay on the developer's machine, never in this repo. Only param tables exported as CSV (numbers plus community row names) are committed to `data/processed/`. The game folder is only ever read: work happens on a copy of `regulation.bin`.

| CSVs | Source |
|---|---|
| EquipParamWeapon, ReinforceParamWeapon, CalcCorrectGraph, AttackElementCorrectParam | Smithbox Param Editor CSV export |
| CharaInitParam (starting classes and keepsakes), BonfireWarpParam (sites of grace), BonfireWarpSubCategoryParam, ShopLineupParam, ShopLineupParam_Recipe, NpcParam, SpEffectParam, ItemLotParam_enemy, ItemLotParam_map, GameAreaParam, WorldMapPointParam, WorldMapPlaceNameParam, EquipParamGoods, EquipParamProtector, EquipParamAccessory, EquipParamGem, Magic, SwordArtsParam, EquipMtrlSetParam, ThrowParam, AtkParam_Pc, BehaviorParam_PC, AssetEnvironmentGeometryParam | WitchyBND + `pipeline/witchy_to_csv.py` |
| MapPlacements (enemies, corpse/chest pickups and gatherables with positions, per map) | Map files exported with Smithbox + `pipeline/map_placements.py` |

To re-export with WitchyBND: copy `regulation.bin` out of the game folder, run `WitchyBND.exe -s regulation.bin`, then `WitchyBND.exe -s <Param>.param` for each param in the unpacked `regulation-bin` folder, and convert:

```
uv run python -m pipeline.witchy_to_csv <path>/regulation-bin BonfireWarpParam ShopLineupParam ...
```

Both routes give identical values; the four weapon tables were cross-checked value for value.

### Map placements

Map files (`map/mapstudio/*.msb.dcx`) come from Smithbox's file browser, which reads the packed game archives. Its project must live **outside** the game folder (we use `C:\EldenTools\smithbox-project`); a project inside the game folder once caused Smithbox to save over `regulation.bin`. Shadow of the Erdtree maps (`m61_*`) fail to export without the DLC and are skipped anyway. Then:

```
uv run python -m pipeline.map_placements C:/EldenTools/smithbox-project/map/mapstudio --work C:/EldenTools/maps
```

This copies the base-game maps into the work folder, converts them with WitchyBND, and writes `data/processed/MapPlacements.csv`. The map files themselves are never committed.
