"""Streamlit chat page. A fake backend stands in for httpx.post; nothing calls the API."""

import json
from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parents[1] / "frontend" / "app.py")


@pytest.fixture
def backend(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Every request the page sends; each gets the reply 'answer to <question>'."""
    sent: list[dict] = []

    def fake_post(url: str, json: dict, timeout: float) -> httpx.Response:
        sent.append(json)
        reply = {"reply": f"answer to {json['message']}", "tool_calls": []}
        return httpx.Response(200, json=reply, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    return sent


def chat(app: AppTest) -> list[tuple[str, str]]:
    return [(m["role"], m["content"]) for m in app.session_state.messages]


def test_a_question_gets_its_answer(backend: list[dict]) -> None:
    app = AppTest.from_file(APP).run()
    app.chat_input[0].set_value("hi").run()
    assert chat(app) == [("user", "hi"), ("assistant", "answer to hi")]
    assert backend[0]["history"] == [] and backend[0]["voice"] == "default"


def test_an_abandoned_question_is_answered_on_the_next_run(backend: list[dict]) -> None:
    app = AppTest.from_file(APP).run()
    # As left behind when a click stopped the script mid-request.
    app.session_state.messages = [
        {"role": "user", "content": "first", "voice": "in_character"},
        {"role": "user", "content": "second", "voice": "default"},
    ]
    app.run()
    assert chat(app) == [
        ("user", "first"),
        ("assistant", "answer to first"),
        ("user", "second"),
        ("assistant", "answer to second"),
    ]
    # Each keeps the voice it was asked in; the second sees the first exchange.
    assert [b["voice"] for b in backend] == ["in_character", "default"]
    assert backend[1]["history"] == [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "answer to first"},
    ]


def test_a_failed_turn_isnt_sent_as_history(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[dict] = []

    def failing_post(url: str, json: dict, timeout: float) -> httpx.Response:
        sent.append(json)
        return httpx.Response(503, json={"detail": "down"}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", failing_post)
    app = AppTest.from_file(APP).run()
    app.chat_input[0].set_value("one").run()
    app.chat_input[0].set_value("two").run()
    assert "Backend error (503): down" in app.session_state.messages[1]["content"]
    assert sent[1]["history"] == []


@pytest.fixture(autouse=True)
def progress_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep the tests from reading or writing the real saved progress."""
    path = tmp_path / "progress.json"
    monkeypatch.setenv("PROGRESS_FILE", str(path))
    return path


def test_in_character_questions_carry_the_hint_level(backend: list[dict]) -> None:
    app = AppTest.from_file(APP).run()
    app.session_state["voice"] = "in_character"
    app.run()
    app.session_state["hint"] = "cryptic"
    app.run()
    app.chat_input[0].set_value("where is the physick flask?").run()
    assert (backend[0]["voice"], backend[0]["hint"]) == ("in_character", "cryptic")


def test_default_voice_sends_explicit(backend: list[dict]) -> None:
    app = AppTest.from_file(APP).run()
    app.chat_input[0].set_value("hi").run()
    assert backend[0]["hint"] == "explicit"


def test_progress_is_saved_and_sent(backend: list[dict], progress_file: Path) -> None:
    app = AppTest.from_file(APP).run()
    assert not progress_file.exists()  # nothing to save until something is entered
    level = next(n for n in app.number_input if n.label.startswith("Rune level"))
    strength = next(n for n in app.number_input if n.label == "Str")
    level.set_value(30).run()
    strength.set_value(18).run()
    app.chat_input[0].set_value("AR of a Claymore +5?").run()
    sent = backend[0]["progress"]
    assert (sent["level"], sent["strength"], sent["dexterity"]) == (30, 18, None)
    assert json.loads(progress_file.read_text(encoding="utf-8")) == sent


def test_saved_progress_is_loaded(backend: list[dict], progress_file: Path) -> None:
    progress_file.write_text(json.dumps({"level": 40, "defeated": ["Tree Sentinel"]}))
    app = AppTest.from_file(APP).run()
    level = next(n for n in app.number_input if n.label.startswith("Rune level"))
    assert level.value == 40
    assert app.multiselect[0].value == ["Tree Sentinel"]
    app.chat_input[0].set_value("what next?").run()
    assert backend[0]["progress"]["defeated"] == ["Tree Sentinel"]


def test_clear_all_asks_first_then_empties_the_playthrough(
    backend: list[dict], progress_file: Path
) -> None:
    progress_file.write_text(
        json.dumps({"level": 40, "strength": 18, "defeated": ["Tree Sentinel"], "notes": "x"})
    )
    app = AppTest.from_file(APP).run()
    app.button(key="clear_progress").click().run()
    assert "can't be undone" in app.warning[0].value
    app.button(key="clear_cancel").click().run()  # cancel keeps everything
    assert json.loads(progress_file.read_text(encoding="utf-8"))["level"] == 40
    assert not app.warning

    app.button(key="clear_progress").click().run()
    app.button(key="clear_yes").click().run()
    assert json.loads(progress_file.read_text(encoding="utf-8")) == {}
    assert all(n.value == 0 for n in app.number_input)
    assert app.multiselect[0].value == [] and app.text_area[0].value == ""
    assert app.button(key="clear_progress").disabled  # nothing left to clear
    app.chat_input[0].set_value("what next?").run()
    assert backend[0]["progress"] == {}
