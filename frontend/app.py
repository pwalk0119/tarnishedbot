"""Streamlit chat UI for TarnishedBot.

Run from the project root:
    uv run streamlit run frontend/app.py
"""

import json
import os

import httpx
import streamlit as st
from dotenv import load_dotenv

load_dotenv()
BACKEND_URL = os.getenv("BACKEND_URL", "http://localhost:8000").rstrip("/")
REQUEST_TIMEOUT = 120

st.set_page_config(page_title="TarnishedBot", page_icon="🗡️")
st.title("TarnishedBot")
st.caption("Your guide to Limgrave. Game data: Elden Ring 1.17.2 / regulation 1.17.3.")

VOICES = {"default": "Default mode", "in_character": "In-character"}

if "messages" not in st.session_state:
    st.session_state.messages = []

# Switching voice keeps the chat: messages live in session_state, and the voice
# only changes how the next reply is written.
with st.sidebar:
    voice = (
        st.segmented_control(
            "Voice",
            options=list(VOICES),
            format_func=VOICES.get,
            default="default",
            key="voice",
            help="Changes how replies are written. Your chat history stays.",
        )
        or "default"
    )


def show_tool_calls(calls: list[dict]) -> None:
    if not calls:
        return
    with st.expander(f"Tools used ({len(calls)})"):
        for call in calls:
            label = "error" if call.get("is_error") else "ok"
            st.markdown(f"**{call['name']}** ({label})")
            st.code(json.dumps(call["input"], indent=2), language="json")
            if call.get("is_error"):
                st.caption(call.get("result", ""))


def error_detail(resp: httpx.Response) -> str:
    try:
        return str(resp.json().get("detail", resp.text))
    except ValueError:
        return resp.text


def first_unanswered(messages: list[dict]) -> int | None:
    """Index of the first question with no reply after it, or None."""
    for i, msg in enumerate(messages):
        if msg["role"] == "user" and (i + 1 == len(messages) or messages[i + 1]["role"] == "user"):
            return i
    return None


def ask_backend(messages: list[dict], index: int) -> dict:
    """Get the reply to messages[index] as an assistant message."""
    question = messages[index]
    history = [
        {"role": m["role"], "content": m["content"]} for m in messages[:index] if m.get("ok", True)
    ]
    tool_calls: list[dict] = []
    ok = False
    try:
        resp = httpx.post(
            f"{BACKEND_URL}/chat",
            json={
                "message": question["content"],
                "history": history,
                "voice": question.get("voice", "default"),
            },
            timeout=REQUEST_TIMEOUT,
        )
        if resp.is_success:
            data = resp.json()
            reply, tool_calls, ok = data["reply"], data.get("tool_calls", []), True
        else:
            reply = f"Backend error ({resp.status_code}): {error_detail(resp)}"
    except httpx.HTTPError as exc:
        reply = f"Couldn't reach the backend at {BACKEND_URL}: {exc}"
    return {"role": "assistant", "content": reply, "tool_calls": tool_calls, "ok": ok}


# A question is stored before it's sent, with the voice it was asked in. Any click
# (the voice switch, say) restarts this script and abandons a request in flight, so
# each run answers whatever question is still unanswered instead of losing it.
if prompt := st.chat_input("Ask about Limgrave..."):
    st.session_state.messages.append({"role": "user", "content": prompt, "voice": voice})

messages = st.session_state.messages
pending = first_unanswered(messages)
for i, msg in enumerate(messages):
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])
        show_tool_calls(msg.get("tool_calls", []))
    if i == pending:
        with st.chat_message("assistant"), st.spinner("Thinking..."):
            answer = ask_backend(messages, i)
        # Failed turns stay on screen but aren't sent back as history.
        if not answer["ok"]:
            msg["ok"] = False
        messages.insert(i + 1, answer)
        st.rerun()  # redraw in order, then answer the next question if there is one
