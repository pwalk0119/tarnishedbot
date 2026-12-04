"""Load the evaluation questions and grade replies with fixed, repeatable checks."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.chat import (
    DEFAULT_HINT,
    DEFAULT_VOICE,
    TOOL_HANDLERS,
    HintLevel,
    Progress,
    ToolCall,
    Voice,
)

QUESTIONS_PATH = Path(__file__).parent / "questions.yaml"
Source = Literal["in_game", "calculator", "params", "guide", "rule"]
Term = int | str


class Expect(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tools: list[str] = []
    no_tools: list[str] = []
    max_tool_calls: int | None = None
    contains: list[Term | list[Term]] = []
    not_contains: list[Term] = []

    @field_validator("tools", "no_tools")
    @classmethod
    def _known_tools(cls, names: list[str]) -> list[str]:
        unknown = [n for n in names if n not in TOOL_HANDLERS]
        if unknown:
            raise ValueError(f"unknown tools: {unknown}")
        return names


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    category: str
    source: Source
    ask: str | list[str] = Field(min_length=1)
    voice: Voice = DEFAULT_VOICE
    hint: HintLevel = DEFAULT_HINT
    progress: Progress | None = None
    gap: str | None = None
    expect: Expect

    @property
    def turns(self) -> list[str]:
        return [self.ask] if isinstance(self.ask, str) else self.ask


def load_questions(path: Path = QUESTIONS_PATH) -> list[Question]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    questions = [Question.model_validate(q) for q in raw["questions"]]
    ids = [q.id for q in questions]
    repeated = sorted({i for i in ids if ids.count(i) > 1})
    if repeated:
        raise ValueError(f"repeated question ids: {repeated}")
    return questions


def normalize(text: str) -> str:
    """Drop formatting that shouldn't decide a check: case, bold, number commas, curly quotes."""
    text = text.replace("’", "'").replace("‘", "'").replace("**", "")
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text)
    return text.lower()


def term_found(term: Term, reply: str) -> bool:
    text = normalize(reply)
    if isinstance(term, str) and term.startswith("re:"):
        return re.search(term[3:], text, re.IGNORECASE) is not None
    wanted = re.escape(normalize(str(term)))
    before, after = r"(?<!\w)", r"(?!\w)"
    if isinstance(term, int):
        # A whole number must not match inside a decimal either.
        before, after = r"(?<![\w.])", r"(?!\w|\.\d)"
    return re.search(f"{before}{wanted}{after}", text) is not None


def grade(expect: Expect, reply: str, calls: Sequence[ToolCall]) -> list[str]:
    """Return every failed check. An empty list means the reply passes."""
    problems = []
    called = {c.name for c in calls}
    problems += [f"didn't call {t}" for t in expect.tools if t not in called]
    problems += [f"called {t}" for t in expect.no_tools if t in called]
    if expect.max_tool_calls is not None and len(calls) > expect.max_tool_calls:
        problems.append(f"{len(calls)} tool calls, limit {expect.max_tool_calls}")
    for item in expect.contains:
        options = item if isinstance(item, list) else [item]
        if not any(term_found(o, reply) for o in options):
            problems.append("missing " + " or ".join(repr(o) for o in options))
    problems += [f"contains {t!r}" for t in expect.not_contains if term_found(t, reply)]
    if not reply.strip():
        problems.append("empty reply")
    return problems
