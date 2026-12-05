"""Streamlit chat UI for TarnishedBot.

Run from the project root:
    uv run streamlit run frontend/app.py
"""

import json
import os
import re
from pathlib import Path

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
HINTS = {"cryptic": "Cryptic", "directional": "Directional", "explicit": "Explicit"}
STATS = ["strength", "dexterity", "intelligence", "faith", "arcane"]
ROOT = Path(__file__).resolve().parents[1]
# Saved on this machine so progress survives a page reload or restart.
PROGRESS_FILE = Path(os.getenv("PROGRESS_FILE", ROOT / "data" / "user" / "progress.json"))


def guide_bosses() -> list[str]:
    """Boss and field boss names from the guide, for the 'bosses defeated' picker."""
    names = []
    for folder in ("boss", "field_boss"):
        for path in sorted((ROOT / "guide" / "entries" / folder).glob("*.md")):
            if m := re.search(r"^title:\s*(.+)$", path.read_text(encoding="utf-8"), re.M):
                names.append(m.group(1).strip())
    return names


def load_progress() -> dict:
    try:
        data = json.loads(PROGRESS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_progress(progress: dict) -> None:
    try:
        PROGRESS_FILE.parent.mkdir(parents=True, exist_ok=True)
        PROGRESS_FILE.write_text(json.dumps(progress, indent=2), encoding="utf-8")
    except OSError as exc:
        st.sidebar.warning(f"Couldn't save your progress: {exc}")


if "messages" not in st.session_state:
    st.session_state.messages = []
if "progress" not in st.session_state:
    st.session_state.progress = load_progress()
# Bumped by "Clear all" so every playthrough field is recreated empty.
if "progress_gen" not in st.session_state:
    st.session_state.progress_gen = 0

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
    hint = "explicit"
    if voice == "in_character":
        hint = (
            st.segmented_control(
                "Hints",
                options=list(HINTS),
                format_func=HINTS.get,
                default="explicit",
                key="hint",
                help="How much a guide answer gives away: a cryptic riddle, directions, or "
                "the full answer. Ask for another hint to go one level clearer.",
            )
            or "explicit"
        )

    saved = st.session_state.progress
    gen = st.session_state.progress_gen
    with st.expander("Your playthrough", expanded=False):
        st.caption("Saved on this computer. Used to fill in your stats and skip what you've done.")
        level = st.number_input(
            "Rune level (0 = not set)", 0, 713, saved.get("level") or 0, key=f"level_{gen}"
        )
        cols = st.columns(5)
        stats = {}
        for col, stat in zip(cols, STATS, strict=True):
            stats[stat] = col.number_input(
                stat[:3].title(), 0, 99, saved.get(stat) or 0, key=f"{stat}_{gen}"
            )
        bosses = guide_bosses()
        defeated = st.multiselect(
            "Bosses defeated",
            options=sorted(set(bosses) | set(saved.get("defeated", []))),
            default=saved.get("defeated", []),
            accept_new_options=True,
            key=f"defeated_{gen}",
        )
        notes = st.text_area(
            "Notes (items, where you are)",
            saved.get("notes", ""),
            max_chars=1000,
            key=f"notes_{gen}",
        )
        anything = bool(level or any(stats.values()) or defeated or notes.strip())
        if not st.session_state.get("confirm_clear"):
            if st.button("Clear all", key="clear_progress", disabled=not anything):
                st.session_state.confirm_clear = True
                st.rerun()
        else:
            st.warning("Clear your rune level, stats, bosses and notes? This can't be undone.")
            yes, cancel = st.columns(2)
            if yes.button("Yes, clear all", key="clear_yes", type="primary"):
                st.session_state.progress = {}
                save_progress({})
                st.session_state.progress_gen += 1
                st.session_state.confirm_clear = False
                st.rerun()
            if cancel.button("Cancel", key="clear_cancel"):
                st.session_state.confirm_clear = False
                st.rerun()
    progress = {
        "level": level or None,
        **{s: v or None for s, v in stats.items()},
        "defeated": defeated,
        "notes": notes,
    }
    unchanged = {"level": None, **dict.fromkeys(STATS), "defeated": [], "notes": "", **saved}
    if progress != unchanged:
        st.session_state.progress = progress
        save_progress(progress)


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
                "hint": question.get("hint", "explicit"),
                "progress": st.session_state.progress,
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
    st.session_state.messages.append(
        {"role": "user", "content": prompt, "voice": voice, "hint": hint}
    )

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
