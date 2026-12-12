"""Streamlit page for human mode (DESIGN.md §3.4, §5).

Two views, picked in the sidebar:
- Session: the chat view (chat.py). It runs the shared run function in a
  background thread with a StreamlitUser, and shows G1 and G2 as cards in the
  conversation. The baseline uses the same view and never shows a card (OD13).
- Gate preview: the cards on the sample gates in
  design/samples/gate_messages.json. Nothing is sent to an agent; a submitted
  card shows the GateResponse it would send.

    streamlit run harness/ui/app.py
    streamlit run harness/ui/app.py -- --case case1_systematic_review --agent proposed --provider anthropic --study-session 2
    streamlit run harness/ui/app.py -- --gates path/to/gate_messages.json

--case, --agent, --provider and --study-session only preselect the setup
page; the person running the study confirms them there before starting. The
study session has no default: it must be picked every time, and
--study-session preselects only the first session after the server starts.

One participant session per server process (DESIGN.md §3.4).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import streamlit as st
from pydantic import ValidationError

if __package__ in (None, ""):  # `streamlit run harness/ui/app.py` runs this as a script
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from harness.config import PROVIDERS  # noqa: E402
from harness.contracts import GATE_ADAPTER, gate_text_errors  # noqa: E402
from harness.ui.cards import render_gate_card, reset_card, submitted_response  # noqa: E402
from harness.ui.chat import render_session_page, session_open  # noqa: E402

DEFAULT_GATES = Path(__file__).resolve().parents[2] / "design" / "samples" / "gate_messages.json"


def parse_args(argv):
    parser = argparse.ArgumentParser(description="Literature-review sessions and gate-card preview")
    parser.add_argument("--gates", type=Path, default=DEFAULT_GATES,
                        help="a JSON file with a 'gates' list (default: the design samples)")
    parser.add_argument("--case", help="the case selected on the setup page (default: _toy)")
    parser.add_argument("--agent", choices=["proposed", "baseline"], help="the agent selected on the setup page")
    parser.add_argument("--provider", choices=PROVIDERS,
                        help="the provider selected on the setup page (default: fake for the proposed agent). "
                             "The setup page can still change all three before a session starts.")
    parser.add_argument("--study-session", choices=["none", "1", "2"],
                        help="the user-study session selected on the setup page: 1, 2, or none (not a study "
                             "session). Without it the setup page asks; session 2 adds the comparison question.")
    return parser.parse_known_args(argv)[0]


@st.cache_data
def load_gates(path: str):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    gates, errors = [], []
    for i, raw in enumerate(data.get("gates", [])):
        try:
            gates.append(GATE_ADAPTER.validate_python(raw))
        except ValidationError as exc:
            errors.append(f"gate {i} ({raw.get('gate_id', '?')}): {exc.error_count()} contract error(s)\n{exc}")
    return gates, errors


def main():
    args = parse_args(sys.argv[1:])
    st.set_page_config(page_title="Literature review", layout="wide")
    with st.sidebar:
        view = st.radio("View", ["Session", "Gate preview"], horizontal=True,
                        disabled=session_open(),
                        help="Gate preview is off while a session is open")
    if view == "Session":
        render_session_page({"case": args.case, "agent": args.agent, "provider": args.provider,
                             "study_session": args.study_session})
    else:
        preview(args)


def preview(args):
    gates, errors = load_gates(str(args.gates))
    for e in errors:
        st.error(e)
    if not gates:
        st.stop()

    labels = {g.gate_id: f"{'G1 · plan' if g.kind == 'plan' else 'G2 · paper set and outline'} ({g.gate_id})"
              for g in gates}
    with st.sidebar:
        st.header("Gate cards preview")
        st.caption("Sample gates only. Nothing is sent to an agent.")
        choice = st.radio("Gate", list(labels), format_func=labels.get)
        st.caption(f"Source: `{args.gates.name}`")
        reset = st.button("Reset this card")

    gate = next(g for g in gates if g.gate_id == choice)
    if reset:
        reset_card(gate)
        st.rerun()
    for problem in gate_text_errors(gate):
        st.warning(f"Text rendering: {problem}")

    with st.chat_message("assistant"):
        render_gate_card(gate)

    response = submitted_response(gate)
    if response is not None:
        with st.chat_message("user"):
            st.markdown("**GateResponse** (what the agent would receive)")
            st.json(response.model_dump(mode="json"))


main()
