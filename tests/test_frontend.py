"""Streamlit chat page. A fake backend stands in for httpx.post; nothing calls the API."""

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
