"""The chat view (DESIGN.md §3.4, §5): one participant session on the shared
run function, with the gate cards inline.

Both agents use this same view (OD13). The baseline never opens a gate, so it
never shows a card. The page polls the session's outbox once a second
(st.fragment), since Streamlit reruns the script on every interaction while
the conversation runs in a background thread.

One participant session per server process: the session lives at process
level (st.cache_resource), not in st.session_state. A refresh, or a second
tab, reattaches to the running session instead of opening a new setup page,
and no tab can start a second (paid) run while one is open.
"""
from __future__ import annotations

import threading

import streamlit as st

from harness.config import (CASES_DIR, MAX_TOOL_CALLS, MAX_USER_TURNS, PROVIDERS, TEST_CASES, load_models,
                            resolve_models)
from harness.survey import addendum as study_addendum
from harness.survey.survey import LIKERT, LIKERT_MAX, LIKERT_MIN, NASA_TLX

from .cards import render_gate_card, restore_response, submitted_response
from .record_view import gate_context, render_record
from .session import DONE, UISession, turn_activity
from .survey_form import CHOICE_LABELS, SKIP, STUDY_SESSION_ARGS, STUDY_SESSIONS, TLX_CHOICES, survey_answers

GATE_PREFIXES = ("gplan-", "gpaper_set-")
PAID_PROVIDERS = {"anthropic", "gemini"}


# ---------- the one session of this server process ----------
@st.cache_resource
def _shared() -> dict:
    return {"state": None, "lock": threading.RLock(), "started": 0}


def _state() -> dict | None:
    return _shared()["state"]


def _lock():
    return _shared()["lock"]


def session_open() -> bool:
    return _state() is not None


def _changed(state: dict) -> None:
    """Every tab rerenders when the shared state changes."""
    state["version"] += 1


def _clear_gate_state() -> None:
    for key in [k for k in st.session_state if str(k).startswith(GATE_PREFIXES)]:
        del st.session_state[key]


def _cases() -> list[str]:
    return sorted(p.parent.name for p in CASES_DIR.glob("*/case.yaml"))


def _index(options: list, value, fallback: int = 0) -> int:
    return options.index(value) if value in options else fallback


# ---------- setup ----------
@st.cache_data(ttl=15, show_spinner=False)
def _freeze_refusal(case: str, agent: str, provider: str) -> str | None:
    """Why run_session would refuse this session (the freeze check, DESIGN.md §6), or None. Only a
    proposed session on a test case is checked; cached briefly, since hashing the frozen files takes
    a moment and the setup page reruns on every click."""
    if agent != "proposed" or case not in TEST_CASES:
        return None
    from harness import freeze
    try:
        freeze.require(provider)
    except freeze.FreezeError as e:
        head, _, reasons = str(e).partition(":\n")
        return head[:1].upper() + head[1:] + ": " + "; ".join(r.strip() for r in reasons.splitlines() if r.strip())
    return None


def _setup(defaults: dict) -> None:
    cfg = load_models()
    st.subheader("Start a session")
    cases = _cases()
    c1, c2, c3 = st.columns(3)
    case = c1.selectbox("Case", cases, index=_index(cases, defaults.get("case"), _index(cases, "_toy")))
    agents = ["proposed", "baseline"]
    agent = c2.selectbox("Agent", agents, index=_index(agents, defaults.get("agent")))
    if agent == "baseline":
        provider = c3.selectbox("Provider", ["anthropic"], help="The baseline runs only on Anthropic")
    else:
        providers = list(PROVIDERS)
        default = defaults.get("provider") or ("fake" if "fake" in providers else cfg.get("provider", "anthropic"))
        provider = c3.selectbox("Provider", providers, index=_index(providers, default),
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
    refused = _freeze_refusal(case, agent, provider)
    if refused:  # run_session would refuse it after Start, with the participant already seated
        st.error("This session can't start here. " + refused)
        st.caption("A proposed session on a test case runs only from the frozen checkout on Anthropic "
                   "(DESIGN.md §6). Check out the freeze tag with nothing else changed, then reload. "
                   "The baseline and the dev case aren't restricted.")
        return

    with st.container(border=True):
        st.markdown("**Your task**")
        st.write(spec.get("goal", "").strip())
        st.caption(f"The first message is fixed and is sent for you. Then type your messages. "
                   f"Send {DONE} when you are finished. At most {MAX_USER_TURNS} messages.")
    sessions = list(STUDY_SESSIONS)
    # --study-session preselects only the server's first session: the next participant's session
    # number is different, so it is picked again (no stale preset to forget).
    preset = STUDY_SESSION_ARGS.get(str(defaults.get("study_session"))) if not _shared()["started"] else None
    study = st.radio("User study (required)", sessions, horizontal=True,
                     index=sessions.index(preset) if preset else None,
                     help="Recorded in survey.json. Study session 2 adds the comparison question "
                          "(study addendum) after the survey.")
    if study is None:
        st.caption("Pick the study session before starting: it decides whether the comparison question is asked.")
    if st.button("Start session", type="primary", disabled=study is None):
        with _lock():
            shared = _shared()
            if shared["state"] is None:  # another tab may have started one meanwhile
                shared["started"] += 1
                _clear_gate_state()
                shared["state"] = {
                    "session": UISession(case, agent, models, study_session=STUDY_SESSIONS[study]).start(),
                    "history": [], "waiting": False, "closed": False, "survey": None, "finished": None,
                    "stopping": False, "case": case, "agent": agent, "provider": provider, "version": 0,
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
        elif kind == "closed":
            state["closed"], state["waiting"] = True, False
        elif kind == "survey":
            state["survey"], state["waiting"] = item, False
        elif kind == "finished":
            state["finished"], state["survey"], state["waiting"] = item, None, False
    if items:
        _changed(state)


def _forward_gate_answers(state: dict) -> None:
    with _lock():
        for item in state["history"]:
            if item["kind"] == "gate" and not item.get("sent"):
                response = submitted_response(item["gate"])
                if response is not None:
                    state["session"].user.answer(response)
                    item["sent"], item["response"] = True, response
                    _changed(state)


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
            if item.get("response") is not None:  # sent, maybe from before a refresh
                restore_response(item["gate"], item["response"])
            elif state["finished"] or state["stopping"]:  # nobody can answer it any more
                with st.chat_message("assistant"):
                    st.caption(f"{item['gate'].title} (not answered: the session ended)")
                continue
            with st.chat_message("assistant"):
                st.caption("The agent needs your approval before it goes on")
                render_gate_card(item["gate"], context=gate_context(state["session"].run_dir, item["gate"]))
        elif kind == "closed":
            st.info(f"The session reached the limit of {MAX_USER_TURNS} messages.")


def _open_gate(state: dict) -> bool:
    return any(i["kind"] == "gate" and not i.get("sent") for i in state["history"])


@st.fragment(run_every=1.0)
def _poll() -> None:
    state = _state()
    if state is None:
        if st.session_state.get("ui_seen") is not None:  # another tab started a new session or cleared it
            st.rerun()
        return
    with _lock():
        _apply(state, state["session"].drain())
    if state["version"] != st.session_state.get("ui_seen"):
        st.rerun()
    if state["finished"] or state["waiting"] or state["survey"] or state["stopping"] or _open_gate(state):
        return
    session = state["session"]
    turn = session.user.turn
    calls = turn_activity(session.activity, turn)
    with st.chat_message("assistant"):
        st.markdown(f"_Working on turn {turn}…_")
        st.progress(min(len(calls) / MAX_TOOL_CALLS, 1.0),
                    text=f"Tool calls this turn: {len(calls)} of {MAX_TOOL_CALLS}")
        for ev in calls[-6:]:
            args = ", ".join(f"{k}={v!r}" for k, v in ev.get("input", {}).items())
            st.caption(f"· {ev['name']}({args})")


# ---------- survey (DESIGN.md §3.4, §8, OD16) ----------
def _survey(state: dict) -> None:
    with st.container(border=True):
        st.markdown("**Session finished. Thank you!** Please answer the short survey (about 3 minutes).")
        st.caption("Every question needs an answer. Choose **Skip** for any question you'd rather not answer.")
        with st.form("survey"):
            pid = st.text_input("Participant ID (as given by the study team)")
            st.markdown("**Part 1 of 2.** Rate each from 0 to 100.")
            tlx = {}
            for key, label, question, lo, hi in NASA_TLX:
                tlx[key] = st.selectbox(f"{label}: {question} (0 = {lo}, 100 = {hi})", TLX_CHOICES + [SKIP],
                                        index=None, placeholder="Choose 0–100 or Skip", key=f"survey-tlx-{key}")
            st.markdown("**Part 2 of 2.** How much do you agree? 1 = strongly disagree, 4 = neutral, "
                        "7 = strongly agree.")
            likert = {}
            for n, _construct, text, _rev in LIKERT:
                likert[n] = st.radio(f"{n}. {text}", list(range(LIKERT_MIN, LIKERT_MAX + 1)) + [SKIP],
                                     index=None, horizontal=True, key=f"survey-likert-{n}")
            addendum = None
            if state["survey"].get("study_session") == 2:
                st.markdown("**One more question**, comparing your two sessions.")
                choice = st.radio(study_addendum.QUESTION, CHOICE_LABELS + [SKIP], index=None,
                                  key="survey-addendum-choice")
                reason = st.text_area(study_addendum.REASON, key="survey-addendum-reason")
                skip_reason = st.checkbox("Skip the why question", key="survey-addendum-skip-reason")
                addendum = {"choice": choice, "reason": reason, "skip_reason": skip_reason}
            submitted = st.form_submit_button("Submit survey", type="primary")
        if submitted:
            answers, missing = survey_answers(pid, tlx, likert, addendum)
            if missing:
                st.error("Please answer (or Skip): " + ", ".join(missing))
                return
            with _lock():
                if state["survey"] is not None:
                    state["session"].survey_inbox.put(answers)
                    state["survey"] = None
                    _changed(state)
            st.rerun()


# ---------- sidebar and page ----------
def _sidebar(state: dict) -> None:
    session = state["session"]
    with st.sidebar:
        st.markdown(f"**Session** · {state['case']} · {state['agent']} · {state['provider']}")
        st.caption(f"Message {session.user.turn} of {MAX_USER_TURNS}")
        if state["finished"] is not None:
            if st.button("New session", type="primary"):
                with _lock():
                    session.stop()
                    _shared()["state"] = None
                _clear_gate_state()
                st.session_state.pop("ui_seen", None)
                st.rerun()
        elif state["stopping"]:
            st.caption("Stopping… the run folder keeps what happened.")
        elif not state["survey"]:
            if st.button("End session now", help="Stops the agent and saves the session as aborted "
                                                  "(not finished with /done). No survey follows."):
                with _lock():
                    state["stopping"], state["waiting"] = True, False
                    _changed(state)
                session.stop("end_session")
                st.rerun()


def _finished(finished: dict) -> None:
    if finished.get("error"):
        st.error(f"The session stopped with an error: {finished['error']}")
    elif finished.get("aborted"):
        why = "the time limit passed" if finished["aborted"] == "idle_timeout" else "it was ended early"
        st.warning(f"The session was aborted because {why}. What happened up to then is saved.")
    elif finished.get("survey") == "timed_out":
        st.warning("The survey wasn't submitted in time; it is saved as not completed.")
    st.success(f"Run saved: `{finished['run_dir']}`" if finished.get("run_dir") else "Session ended.")


def _chat_input(state: dict) -> None:
    session = state["session"]
    # The agent's reply to message MAX_USER_TURNS ends the conversation (channel.run_conversation),
    # so the box stays off from the moment the last message is sent.
    at_cap = state["closed"] or session.user.turn >= MAX_USER_TURNS
    can_type = state["waiting"] and not (at_cap or state["stopping"] or state["finished"])
    placeholder = (f"Message limit reached ({MAX_USER_TURNS} of {MAX_USER_TURNS})" if at_cap
                   else f"Your message ({DONE} to finish)")
    text = st.chat_input(placeholder, disabled=not can_type)
    if not (text and can_type):
        return
    text = text.strip()
    if not text:
        return
    with _lock():
        if not state["waiting"]:  # another tab sent first
            return
        if not text.lower().startswith(DONE):
            state["history"].append({"kind": "user", "text": text, "turn": session.user.turn + 1})
        state["waiting"] = False
        _changed(state)
        session.user.send(text)
    st.rerun()


@st.fragment(run_every=2.0)
def _watch_for_session() -> None:
    """A tab left on the setup page joins a session another tab starts."""
    if session_open():
        st.rerun()


def render_session_page(defaults: dict | None = None) -> None:
    state = _state()
    if state is None:
        st.session_state.pop("ui_seen", None)
        _setup(defaults or {})
        _watch_for_session()
        return
    _forward_gate_answers(state)
    st.session_state["ui_seen"] = state["version"]
    _sidebar(state)
    # Only the proposed agent keeps a review record; the baseline shows the chat alone (OD13).
    if state["agent"] == "proposed":
        chat, review = st.tabs(["Chat", "Review record"])
    else:
        chat, review = st.container(), None
    with chat:
        _history(state)
        _poll()
        if state["survey"]:
            _survey(state)
        if state["finished"]:
            _finished(state["finished"])
    if review is not None:
        live = not (state["finished"] or state["stopping"])
        attention = ("The agent is waiting for your approval in the **Chat** tab." if live and _open_gate(state) else
                     "The session is over: the survey is in the **Chat** tab." if state["survey"] else None)
        with review:
            render_record(state["session"].run_dir, state["case"], state["agent"], attention)
    _chat_input(state)
