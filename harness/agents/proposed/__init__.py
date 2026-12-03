"""The proposed agent: a LangGraph skeleton (DESIGN.md §2). The nodes are
placeholders that call the LLM client with their real output schemas; Phase 1
fills them in.

Rule (§3.6): this package gets the corpus only through BudgetedTools. No file
here may name the case folders or their files; tests/test_agents_skeleton.py
checks it.
"""
from .agent import ProposedAgent

__all__ = ["ProposedAgent"]
