"""Ask the bot every evaluation question and grade the replies. Calls the Claude API.

uv run python -m evaluation.run                     all questions once
uv run python -m evaluation.run --only ar-buff      one or more ids
uv run python -m evaluation.run --category guide
uv run python -m evaluation.run --repeat 3          replies vary, so ask each more than once
uv run python -m evaluation.run --name baseline     save as evaluation/results/baseline.*
uv run python -m evaluation.run --regrade baseline  apply today's checks to saved replies, no API
uv run python -m evaluation.run --questions evaluation/holdout.yaml  another question file
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import anthropic
from pydantic import BaseModel

from backend.chat import HistoryMessage, ToolCall, run_chat
from backend.config import Settings, get_settings
from evaluation.grader import QUESTIONS_PATH, Question, grade, load_questions

RESULTS_DIR = Path(__file__).parent / "results"


class Attempt(BaseModel):
    id: str
    category: str
    source: str
    gap: str | None
    problems: list[str]
    # An API or code failure: no answer to grade, so counted apart from passes and fails.
    error: str | None = None
    seconds: float
    reply: str = ""
    tool_calls: list[ToolCall] = []


class Report(BaseModel):
    started: str
    model: str
    commit: str
    attempts: list[Attempt]


def ask(client: anthropic.Anthropic, settings: Settings, q: Question) -> Attempt:
    start = time.perf_counter()
    base = {"id": q.id, "category": q.category, "source": q.source, "gap": q.gap}
    history: list[HistoryMessage] = []
    try:
        for turn in q.turns:
            result = run_chat(
                client,
                settings.claude_model,
                turn,
                history,
                database_url=settings.database_url,
                voice=q.voice,
                hint=q.hint,
                progress=q.progress,
            )
            # An empty reply can't be stored as history; if it's the last, it fails grading.
            if result.reply:
                history += [
                    HistoryMessage(role="user", content=turn),
                    HistoryMessage(role="assistant", content=result.reply),
                ]
    except Exception as exc:  # one bad question shouldn't end the run
        seconds = time.perf_counter() - start
        return Attempt(**base, problems=[], error=f"{type(exc).__name__}: {exc}", seconds=seconds)
    return Attempt(
        **base,
        problems=grade(q.expect, result.reply, result.tool_calls),
        seconds=time.perf_counter() - start,
        reply=result.reply,
        tool_calls=result.tool_calls,
    )


def outcome(attempts: list[Attempt]) -> str:
    """pass or fail when every graded attempt agrees, otherwise mixed."""
    graded = [a for a in attempts if not a.error]
    if not graded:
        return "error"
    passes = sum(not a.problems for a in graded)
    return "pass" if passes == len(graded) else "mixed" if passes else "fail"


def _tally(attempts: list[Attempt]) -> str:
    graded = [a for a in attempts if not a.error]
    return f"{sum(not a.problems for a in graded)}/{len(graded)}"


def to_markdown(report: Report) -> str:
    by_id: dict[str, list[Attempt]] = defaultdict(list)
    groups: dict[str, dict[str, list[Attempt]]] = {
        "Category": defaultdict(list),
        "Expected answer from": defaultdict(list),
    }
    for a in report.attempts:
        by_id[a.id].append(a)
        groups["Category"][a.category].append(a)
        groups["Expected answer from"][a.source].append(a)
    no_gap = [a for a in report.attempts if not a.gap]
    gaps = [a for a in report.attempts if a.gap]
    errors = sum(bool(a.error) for a in report.attempts)

    out = [
        "# Evaluation results",
        "",
        f"{report.started}, model `{report.model}`, commit `{report.commit}`",
        "",
        f"- Overall: {_tally(report.attempts)} replies passed",
        f"- Without known gaps: {_tally(no_gap)}",
        f"- Known gaps: {_tally(gaps)}",
        f"- Not graded because of errors: {errors}",
        "",
    ]
    for label, rows in groups.items():
        out += [f"| {label} | Passed |", "|---|---|"]
        out += [f"| {name} | {_tally(items)} |" for name, items in rows.items()]
        out.append("")
    out += ["| Question | Result | Passed | Problems |", "|---|---|---|---|"]
    for qid, items in by_id.items():
        notes = sorted({p for a in items for p in a.problems} | {a.error for a in items if a.error})
        text = "; ".join(notes).replace("|", "\\|").replace("\n", " ")
        gap = " (known gap)" if items[0].gap else ""
        out.append(f"| {qid}{gap} | {outcome(items)} | {_tally(items)} | {text} |")
    return "\n".join(out) + "\n"


def regrade(report: Report, questions: list[Question]) -> Report:
    """Grade saved replies again with the current checks. Errors stay ungraded."""
    by_id = {q.id: q for q in questions}
    missing = sorted({a.id for a in report.attempts} - set(by_id))
    if missing:
        raise ValueError(f"saved replies have no question now: {missing}")
    attempts = []
    for a in report.attempts:
        q = by_id[a.id]
        problems = [] if a.error else grade(q.expect, a.reply, a.tool_calls)
        fields = {"category": q.category, "source": q.source, "gap": q.gap, "problems": problems}
        attempts.append(a.model_copy(update=fields))
    return report.model_copy(update={"attempts": attempts})


def save(report: Report, stem: str) -> None:
    RESULTS_DIR.mkdir(exist_ok=True)
    for suffix, text in (
        ("json", report.model_dump_json(indent=2)),
        ("md", to_markdown(report)),
    ):
        (RESULTS_DIR / f"{stem}.{suffix}").write_text(text, encoding="utf-8", newline="\n")
    print(f"\n{_tally(report.attempts)} passed. Saved evaluation/results/{stem}.md and .json")


def current_commit() -> str:
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], capture_output=True, text=True).stdout.strip()

    dirty = git("status", "--porcelain", "--untracked-files=no")
    return (git("rev-parse", "--short", "HEAD") or "unknown") + (
        " + uncommitted changes" if dirty else ""
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Grade the bot on the evaluation questions.")
    parser.add_argument("--only", nargs="+", help="question ids")
    parser.add_argument("--category")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--name", help="file name for the results (default: the date and time)")
    parser.add_argument("--regrade", metavar="NAME", help="regrade a saved run; no API calls")
    parser.add_argument(
        "--questions",
        type=Path,
        default=QUESTIONS_PATH,
        help="question file (default: evaluation/questions.yaml)",
    )
    args = parser.parse_args(argv)
    if args.repeat < 1 or args.workers < 1:
        parser.error("--repeat and --workers must be at least 1")

    questions = load_questions(args.questions)
    if args.regrade:
        saved = (RESULTS_DIR / f"{args.regrade}.json").read_text(encoding="utf-8")
        save(regrade(Report.model_validate_json(saved), questions), args.regrade)
        return 0
    unknown = set(args.only or ()) - {q.id for q in questions}
    if unknown:
        parser.error(f"unknown ids: {', '.join(sorted(unknown))}")
    chosen = [
        q
        for q in questions
        if (not args.only or q.id in args.only)
        and (not args.category or q.category == args.category)
    ]
    if not chosen:
        parser.error("no questions match")

    settings = get_settings()
    if not settings.anthropic_api_key:
        print("ANTHROPIC_API_KEY is not set. Add it to .env.")
        return 2
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key, max_retries=10)
    now = datetime.now()
    commit = current_commit()

    # Load the embedding model and index once, before several threads want them.
    from tools.guide_search import search_guide

    search_guide("warm up")
    jobs = [q for q in chosen for _ in range(args.repeat)]
    attempts = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for a in pool.map(lambda q: ask(client, settings, q), jobs):
            attempts.append(a)
            state = "ERROR" if a.error else "FAIL" if a.problems else "pass"
            print(f"{state:5} {a.id}  {a.error or '; '.join(a.problems)}", flush=True)

    report = Report(
        started=f"{now:%Y-%m-%d %H:%M}",
        model=settings.claude_model,
        commit=commit,
        attempts=attempts,
    )
    save(report, args.name or f"{now:%Y%m%d-%H%M%S}")
    return 1 if any(a.error for a in attempts) else 0


if __name__ == "__main__":
    sys.exit(main())
