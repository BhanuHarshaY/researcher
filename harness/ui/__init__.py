"""Streamlit interface for human mode (DESIGN.md §3.4, §5).

gate_edits: table rows <-> GateResponse edits (no Streamlit import; unit tested).
cards:      the G1 plan card and the G2 review queue + outline card.
app:        the page. Phase 0 previews the sample gates; Phase 1 adds the chat
            view and the StreamlitUser on the shared run function.
"""
