"""Evaluation question file, grader and report. Nothing here calls the API."""

import pytest
from pydantic import ValidationError

from backend.chat import ToolCall
from evaluation.grader import (
    QUESTIONS_PATH,
    Expect,
    Question,
    grade,
    load_questions,
    term_found,
)
from evaluation.run import Attempt, Report, outcome, regrade, to_markdown

HOLDOUT_PATH = QUESTIONS_PATH.with_name("holdout.yaml")


def call(name: str) -> ToolCall:
    return ToolCall(name=name, input={}, is_error=False, result="{}")


def attempt(problems: list[str] | None = None, error: str | None = None) -> Attempt:
    return Attempt(
        id="q",
        category="c",
        source="rule",
        gap=None,
        problems=problems or [],
        error=error,
        seconds=1.0,
    )


@pytest.mark.parametrize("path", [QUESTIONS_PATH, HOLDOUT_PATH])
def test_question_file_loads(path):
    questions = load_questions(path)
    assert len(questions) >= 30
    for q in questions:
        e = q.expect
        assert e.tools or e.contains or e.not_contains or e.no_tools, q.id


def test_holdout_questions_are_new():
    tuned = load_questions(QUESTIONS_PATH)
    holdout = load_questions(HOLDOUT_PATH)
    assert not {q.id for q in tuned} & {q.id for q in holdout}
    assert not {str(q.ask) for q in tuned} & {str(q.ask) for q in holdout}


@pytest.mark.parametrize(
    ("term", "reply", "found"),
    [
        (72, "**72** AR", True),
        (72, "172 AR", False),
        (72, "72.5 AR", False),
        (72, "That's 72.", True),
        (4174, "4,174 HP", True),
        (4174, "14,174 HP", False),
        ("Shabriri's Woe", "shabriri’s woe", True),
        ("guide", "guidance of grace", False),
        (r"re:\?", "What level?", True),
    ],
)
def test_term_found(term, reply, found):
    assert term_found(term, reply) is found


def test_grade_reports_each_problem():
    expect = Expect(
        tools=["search_guide"],
        no_tools=["lookup_weapon"],
        max_tool_calls=1,
        contains=["Elleh", ["Kale", "Merchant"]],
        not_contains=["draft"],
    )
    problems = grade(expect, "A draft.", [call("lookup_weapon"), call("lookup_weapon")])
    assert len(problems) == 6
    assert grade(expect, "Kale, at the Church of Elleh", [call("search_guide")]) == []


def test_empty_reply_never_passes():
    assert grade(Expect(not_contains=["x"]), " ", []) == ["empty reply"]


def test_bad_questions_are_rejected(tmp_path):
    with pytest.raises(ValidationError):
        Expect(tools=["no_such_tool"])
    with pytest.raises(ValidationError):
        Expect(contians=["typo"])
    path = tmp_path / "q.yaml"
    item = "  - {id: a, category: c, source: rule, ask: hi, expect: {contains: [x]}}\n"
    path.write_text("questions:\n" + item * 2, encoding="utf-8")
    with pytest.raises(ValueError, match="repeated"):
        load_questions(path)


def test_outcome_and_report():
    ok, bad, err = attempt(), attempt(problems=["missing 1|2"]), attempt(error="boom")
    assert outcome([ok]) == outcome([ok, err]) == "pass"
    assert outcome([bad]) == "fail"
    assert outcome([ok, bad]) == "mixed"
    assert outcome([err]) == "error"
    text = to_markdown(Report(started="now", model="m", commit="c", attempts=[ok, bad, err]))
    assert "Overall: 1/2 replies passed" in text
    assert "errors: 1" in text
    assert "missing 1\\|2" in text


def test_regrade_uses_current_checks_and_keeps_errors():
    q = Question(id="q", category="new", source="rule", ask="hi", expect={"contains": ["x"]})
    old = Report(
        started="now", model="m", commit="c", attempts=[attempt(["stale"]), attempt(error="boom")]
    )
    old.attempts[0].reply = "x"
    first, second = regrade(old, [q]).attempts
    assert (first.problems, first.category) == ([], "new")
    assert (second.problems, second.error) == ([], "boom")
