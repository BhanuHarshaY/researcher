"""The chat view (DESIGN.md §3.4, §5): one participant session on the shared
run function, with the gate cards inline.

Both agents use this same view (OD13). The baseline never opens a gate, so it
never shows a card. The page polls the session's outbox once a second
(st.fragment), since Streamlit reruns the script on every interaction while
the conversation runs in a background thread.
"""
from __future__ import annotations

import streamlit as st

from harness.config import CASES_DIR, MAX_TOOL_CALLS, MAX_USER_TURNS, PROVIDERS, load_models, resolve_models

from .cards import render_gate_card, submitted_response
from .session import DONE, UISession, turn_activity

GATE_PREFIXES = ("gplan-", "gpaper_set-")
PAID_PROVIDERS = {"anthropic", "gemini"}


def _cases() -> list[str]:
    return sorted(p.parent.name for p in CASES_DIR.glob("*/case.yaml"))


def _state() -> dict | None:
    return st.session_state.get("ui")


def _clear_gate_state() -> None:
    for key in [k for k in st.session_state if str(k).startswith(GATE_PREFIXES)]:
        del st.session_state[key]


# ---------- setup ----------
def _setup() -> None:
    cfg = load_models()
    st.subheader("Start a session")
    cases = _cases()
    c1, c2, c3 = st.columns(3)
    case = c1.selectbox("Case", cases, index=cases.index("_toy") if "_toy" in cases else 0)
    agent = c2.selectbox("Agent", ["proposed", "baseline"])
    if agent == "baseline":
        provider = c3.selectbox("Provider", ["anthropic"], help="The baseline runs only on Anthropic")
    else:
        default = "fake" if "fake" in PROVIDERS else cfg.get("provider", "anthropic")
        provider = c3.selectbox("Provider", list(PROVIDERS), index=list(PROVIDERS).index(default),
                                help="fake costs nothing and needs no API key (development)")
    if provider in PAID_PROVIDERS:
        st.warning(f"Provider **{provider}** calls a paid API: a session costs real credits "
                   "(about $1–3 on Anthropic). Use **fake** to try the interface.")

    try:
        models = resolve_models({**cfg, "provider": provider})
        from harness.run import check_provider, load_case
        check_provider(agent, models)
        spec = load_case(case)["spec"]
    except Exception as e:  # a bad combination is shown, not raised
        st.error(str(e))
        return

    with st.container(border=True):
        st.markdown("**Your task**")
        st.write(spec.get("goal", "").strip())
        st.caption(f"The first message is fixed and is sent for you. Then type your messages. "
                   f"Send {DONE} when you are finished. At most {MAX_USER_TURNS} messages.")
    if st.button("Start session", type="primary"):
        _clear_gate_state()
        st.session_state["ui"] = {
            "session": UISession(case, agent, models).start(),
            "history": [], "waiting": False, "survey": None, "finished": None,
            "case": case, "agent": agent, "provider": provider,
        }
        st.rerun()


# ---------- running ----------
def _apply(state: dict, items: list[dict]) -> None:
    for item in items:
        kind = item["kind"]
        if kind in ("user", "agent", "gate", "closed"):
            state["history"].append(item)
        if kind == "agent":
            state["waiting"] = True
        elif kind == "survey":
            state["survey"] = item
        elif kind == "finished":
            state["finished"] = item
            state["waiting"] = False


def _forward_gate_answers(state: dict) -> None:
    session = state["session"]
    for item in state["history"]:
        if item["kind"] == "gate" and not item.get("sent"):
            response = submitted_response(item["gate"])
            if response is not None:
                session.user.answer(response)
                item["sent"] = True


def _history(state: dict) -> None:
    for item in state["history"]:
        kind = item["kind"]
        if kind == "user":
            with st.chat_message("user"):
                if item.get("fixed"):
                    st.caption("First message (fixed)")
                st.markdown(item["text"])
        elif kind == "agent":
            with st.chat_message("assistant"):
                st.markdown(item["text"])
        elif kind == "gate":
            with st.chat_message("assistant"):
                st.caption("The agent needs your approval before it goes on")
                render_gate_card(item["gate"])
        elif kind == "closed":
            st.info(f"The session reached the limit of {MAX_USER_TURNS} messages.")


def _open_gate(state: dict) -> bool:
    return any(i["kind"] == "gate" and not i.get("sent") for i in state["history"])


@st.fragment(run_every=1.0)
def _poll() -> None:
    state = _state()
    if state is None:
        return
    session = state["session"]
    items = session.drain()
    if items:
        _apply(state, items)
        st.rerun()
    if state["finished"] or state["waiting"] or state["survey"] or _open_gate(state):
        return
    turn = session.user.turn
    calls = turn_activity(session.activity, turn)
    with st.chat_message("assistant"):
        st.markdown(f"_Working on turn {turn}…_")
        st.progress(min(len(calls) / MAX_TOOL_CALLS, 1.0),
                    text=f"Tool calls this turn: {len(calls)} of {MAX_TOOL_CALLS}")
        for ev in calls[-6:]:
            args = ", ".join(f"{k}={v!r}" for k, v in ev.get("input", {}).items())
            st.caption(f"· {ev['name']}({args})")


def _survey(state: dict) -> None:
    item = state["survey"]
    with st.container(border=True):
        st.markdown("**Session finished. Thank you!**")
        st.caption("The post-session survey form comes next (OD16). For now, finishing writes the "
                   "interview notes template to the run folder.")
        if st.button("Finish", type="primary"):
            from harness.survey.survey import write_interview_template
            state["session"].survey_inbox.put(
                lambda run_dir, config: write_interview_template(run_dir, config, None))
            state["survey"] = None
            st.rerun()


def _sidebar(state: dict) -> None:
    session = state["session"]
    with st.sidebar:
        st.markdown(f"**Session** · {state['case']} · {state['agent']} · {state['provider']}")
        st.caption(f"Message {session.user.turn} of {MAX_USER_TURNS}")
        if state["finished"] is None:
            if st.button("End session now", help="Stops the agent; the run folder keeps what happened"):
                session.stop()
        else:
            if st.button("New session", type="primary"):
                session.stop()
                del st.session_state["ui"]
                _clear_gate_state()
                st.rerun()


def render_session_page() -> None:
    state = _state()
    if state is None:
        _setup()
        return
    _forward_gate_answers(state)
    _sidebar(state)
    _history(state)
    _poll()

    if state["survey"]:
        _survey(state)
    finished = state["finished"]
    if finished:
        if finished.get("error"):
            st.error(f"The session stopped with an error: {finished['error']}")
        st.success(f"Run saved: `{finished['run_dir']}`" if finished.get("run_dir") else "Session ended.")

    text = st.chat_input(f"Your message ({DONE} to finish)", disabled=not state["waiting"])
    if text and state["waiting"]:
        text = text.strip()
        if text:
            if not text.lower().startswith(DONE):
                state["history"].append({"kind": "user", "text": text, "turn": state["session"].user.turn + 1})
            state["waiting"] = False
            state["session"].user.send(text)
            st.rerun()
