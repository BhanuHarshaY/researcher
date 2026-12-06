"""Streamlit page for human mode (DESIGN.md §3.4, §5).

Two views, picked in the sidebar:
- Session: the chat view (chat.py). It runs the shared run function in a
  background thread with a StreamlitUser, and shows G1 and G2 as cards in the
  conversation. The baseline uses the same view and never shows a card (OD13).
- Gate preview: the cards on the sample gates in
  design/samples/gate_messages.json. Nothing is sent to an agent; a submitted
  card shows the GateResponse it would send.

    streamlit run harness/ui/app.py
    streamlit run harness/ui/app.py -- --gates path/to/gate_messages.json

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

from harness.contracts import GATE_ADAPTER, gate_text_errors  # noqa: E402
from harness.ui.cards import render_gate_card, reset_card, submitted_response  # noqa: E402

DEFAULT_GATES = Path(__file__).resolve().parents[2] / "design" / "samples" / "gate_messages.json"


def parse_args(argv):
    parser = argparse.ArgumentParser(description="Preview the gate cards")
    parser.add_argument("--gates", type=Path, default=DEFAULT_GATES,
                        help="a JSON file with a 'gates' list (default: the design samples)")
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
                        disabled="ui" in st.session_state,
                        help="Gate preview is off while a session is open")
    if view == "Session":
        from harness.ui.chat import render_session_page
        render_session_page()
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
