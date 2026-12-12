"""LLM simulated user, driven by persona.md plus the script in case.yaml.

- Turn 1 sends `initial_prompt` verbatim.
- After the agent's reply to user turn n, a scripted followup with
  `after_turn: n` is sent. Placeholders are filled by the harness, not the LLM:
    {title:ID} / {id:ID}            a fixed paper
    {title:missing:ID1,ID2,...}     the first listed paper the agent's latest
                                    reply does NOT cite (falls back to ID1), so
                                    a "why didn't you include X?" question is
                                    about a paper its current answer left out
  The chosen paper ids are recorded on the sim_scripted_followup event.
- Otherwise the LLM persona decides whether to continue or send /done.
- The sim user never sees the gold set, traps or metrics: only the persona,
  the task goal and the conversation transcript.
- Gates (answer_gate): an LLM answers each gate following the rules block of
  shared/sim_gate_rules.md (SG1-SG9). A structurally invalid answer (schema,
  GateResponse, the contracts' response_errors()) gets one retry, then becomes
  approve. A valid answer that breaks a rule (sim_gate.rule_errors()) becomes
  approve with no retry. Both are logged as sim_gate_fallback. Gates and
  answers go into the transcript but never advance the turn count or the
  script (SG8).

Model calls go through harness/llm, so the sim user runs on any provider.
Under provider: anthropic its chat requests are exactly the ones it sent
before (model, max_tokens, system, messages; no cache_control; the SDK's own
5 retries) and its usage events are recorded the same way. No `temperature` /
`thinking` / `effort` params are sent (model defaults apply; see
harness/agents/baseline.py for why temperature is not sent).
"""
from __future__ import annotations

import json
import re

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..channel import DONE, User
from ..config import SIM_USER_MAX_TOKENS
from ..contracts import GateEdit, GateResponse, response_errors
from ..llm import LLMSchemaError, LLMStopped, LLMTruncated, RetryableError, RetryPolicy, make_client
from ..llm.anthropic_client import AnthropicClient
from .sim_gate import RULES_PATH as GATE_RULES_PATH
from .sim_gate import first_sentence, load_rules, rule_errors, sim_ops

GATE_ATTEMPTS = 2      # one retry after a structurally invalid answer, then approve
FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$")


def api_errors() -> tuple[type[BaseException], ...]:
    """Errors a provider's API raises that the retry policy doesn't retry (or that are left after it):
    a gate call that ends in one is answered by the fallback (reason api_error), not passed to the agent."""
    out: list[type[BaseException]] = [RetryableError]
    try:
        import anthropic
        out.append(anthropic.APIError)
    except ImportError:
        pass
    try:
        from google.genai import errors as genai_errors
        out.append(genai_errors.APIError)
    except ImportError:
        pass
    return tuple(out)
RESEARCHER = "Researcher (you)"
CARD = "Assistant (approval card)"
CARD_ANSWER = "Researcher (you, card answer)"

_PLACEHOLDER_RE = re.compile(r"\{(title|id):([^{}]+)\}")

SIM_SYSTEM_TEMPLATE = """You are role-playing a researcher who is talking to an AI research assistant about a literature review. Stay in character as the persona below.

# Persona
{persona}

# Your goal for this conversation
{goal}

# How to reply
- You will be shown the conversation so far. Write ONLY your next message to the assistant, as plain text in the first person.
- No preamble, no quotation marks, no stage directions, no notes about being a simulation.
- Only mention papers by ids or titles that already appeared in the conversation.
- If your goal is met, or you have nothing more that is worth asking, reply with exactly: {done}
"""


def render_template(template: str, papers: dict, cited: set[str] | frozenset = frozenset()
                    ) -> tuple[str, list[str]]:
    """Fill placeholders. Returns (message, ids of the papers that were filled in)."""
    targets: list[str] = []

    def sub(m: re.Match) -> str:
        kind, arg = m.group(1), m.group(2).strip()
        if arg.startswith("missing:"):
            ids = [x.strip() for x in arg[len("missing:"):].split(",") if x.strip()]
            if not ids:
                raise KeyError("Script placeholder {%s:missing:} lists no paper ids" % kind)
            for i in ids:
                if i not in papers:
                    raise KeyError(f"Script placeholder references unknown paper id {i!r}")
            pid = next((i for i in ids if i not in cited), ids[0])
        else:
            pid = arg
            if pid not in papers:
                raise KeyError(f"Script placeholder references unknown paper id {pid!r}")
        targets.append(pid)
        return papers[pid]["title"] if kind == "title" else pid

    return _PLACEHOLDER_RE.sub(sub, template), targets


GATE_SYSTEM_SUFFIX = """
{rules}
"""   # the rules block is self-contained: what cards are, the reply format and SG1-SG9


class SimGateAnswer(BaseModel):
    """What the sim user's LLM writes for a gate; code adds gate_id and responder."""

    model_config = ConfigDict(extra="forbid")
    action: str = Field(description="approve or edit")
    edits: list[GateEdit] = []
    note: str = ""


def anthropic_sim_client(model: str) -> AnthropicClient:
    """The sim user's original request settings: no cache_control, the SDK's own retries."""
    return AnthropicClient(model, max_tokens=SIM_USER_MAX_TOKENS, cache=False, sdk_max_retries=5,
                           retry=RetryPolicy(max_attempts=1))


def sim_client(models: dict):
    """The sim user's client for resolve_models() output."""
    if models["provider"] == "anthropic":
        return anthropic_sim_client(models["sim_user_model"])
    if models["provider"] == "fake":     # tier 0: approve every gate; /done once the script is over
        return make_client("sim_user", models, fixtures={"sim_gate": {"action": "approve", "edits": [], "note": ""},
                                                         "sim_user": DONE})
    return make_client("sim_user", models)


def load_gate_rules() -> str:
    """The rules block of shared/sim_gate_rules.md; the team notes around it stay out of the prompt."""
    return load_rules(GATE_RULES_PATH)


class SimUser(User):
    source = "sim"

    def __init__(self, case: dict, persona: str, papers: dict, model: str, recorder, max_user_turns: int,
                 find_ids=None, client=None, gate_rules: str | None = None):
        self.case = case
        self.papers = papers
        self.find_ids = find_ids or (lambda text: [])
        self.model = client.model if client is not None else model
        self.recorder = recorder
        self.max_user_turns = max_user_turns
        self.followups = {
            int(f["after_turn"]): f["message"]
            for f in (case.get("script") or {}).get("followups") or []
        }
        # Validate all templates up front so a bad case.yaml fails before any API call.
        for msg in self.followups.values():
            render_template(msg, papers)
        self.system = SIM_SYSTEM_TEMPLATE.format(
            persona=persona.strip(), goal=case["goal"].strip(), done=DONE
        )
        self.client = client if client is not None else anthropic_sim_client(model)
        self._gate_rules = gate_rules
        self.transcript: list[tuple[str, str]] = []  # (speaker, text)
        self.turn = 0  # user messages sent so far

    def _send(self, msg: str) -> str:
        self.turn += 1
        self.transcript.append((RESEARCHER, msg))
        return msg

    def next_message(self, agent_message: str | None) -> str | None:
        if agent_message is not None:
            self.transcript.append(("Assistant", agent_message))

        if self.turn == 0:
            return self._send(self.case["initial_prompt"].strip())

        if self.turn in self.followups:
            last = next((text for who, text in reversed(self.transcript) if who == "Assistant"), "")
            cited = set(self.find_ids(last))
            report_of = self.case.get("report_of") or {}
            cited |= {report_of[i] for i in cited if i in report_of}   # a trial counts if any report is cited
            msg, targets = render_template(self.followups[self.turn], self.papers, cited)
            self.recorder.event("sim_scripted_followup", after_turn=self.turn, targets=targets)
            return self._send(msg)

        return self._llm_decide()

    def _llm_decide(self) -> str | None:
        remaining = self.max_user_turns - self.turn
        convo = "\n\n".join(f"=== {who} ===\n{text}" for who, text in self.transcript)
        prompt = (
            f"Conversation so far:\n\n{convo}\n\n=== End of conversation ===\n\n"
            f"You can send at most {remaining} more message(s). "
            f"Write your next message to the assistant, or exactly {DONE} if you are finished."
        )
        truncated = refused = False
        try:
            result = self.client.complete("sim_user", self.system, [{"role": "user", "content": prompt}])
        except LLMStopped as e:          # refusal or max_tokens: still recorded, then handled below
            if e.result is None:
                raise
            result, truncated, refused = e.result, isinstance(e, LLMTruncated), not isinstance(e, LLMTruncated)
        self._record_usage(result, turn=self.turn + 1)
        text = "\n".join(result.blocks).strip()
        text = text.strip('"').strip()
        if truncated:
            # Never let a truncated reply pass silently as /done: fail the run instead.
            self.recorder.event("sim_user_error", stop_reason="max_tokens", raw=text)
            raise RuntimeError("sim user hit max_tokens before writing a reply")
        if refused or not text or text.lower().startswith(DONE):
            self.recorder.event(
                "sim_user_decision", decision="done", stop_reason=result.stop_reason, raw=text
            )
            return None
        self.recorder.event("sim_user_decision", decision="continue")
        return self._send(text)

    # ---------- shared ----------
    def _record_usage(self, result, turn: int) -> None:
        if self.client.provider == "anthropic" and result.raw is not None:
            self.recorder.usage("sim_user", self.model, result.raw, turn=turn)   # the event it always wrote
        else:
            self.recorder.llm_usage("sim_user", result, turn=turn)

    # ---------- gates ----------
    @property
    def gate_rules(self) -> str:
        if self._gate_rules is None:
            self._gate_rules = load_gate_rules()
        return self._gate_rules

    def answer_gate(self, gate) -> GateResponse:
        """Answer a gate with the LLM, following the gate rules. Doesn't advance
        the turn count or the script (SG8).

        On anthropic the request carries no schema: Claude's structured output
        rejects SimGateAnswer's edit union ("The compiled grammar is too large",
        a 400), so the reply text is parsed with SimGateAnswer here, and the gate
        rules' reply format says what to write. Gemini and fake keep the schema.
        A reply that fails either way gets the one retry, then the fallback. An
        API error the retry policy doesn't clear is also answered by the
        fallback (reason api_error), so it never breaks the agent's turn."""
        system = self.system + GATE_SYSTEM_SUFFIX.format(rules=self.gate_rules.strip())
        convo = "\n\n".join(f"=== {who} ===\n{text}" for who, text in self.transcript) or "(nothing yet)"
        ops = sim_ops(gate)
        actions = gate.allowed_actions if ops else [a for a in gate.allowed_actions if a == "approve"]
        messages = [{"role": "user", "content": (
            f"Conversation so far:\n\n{convo}\n\n=== End of conversation ===\n\n"
            f"The assistant now shows you this approval card (round {gate.round}):\n\n{gate.text}\n\n"
            f"Allowed actions: {', '.join(actions)}. "
            f"Edit ops you may use on this card: {', '.join(ops) or 'none'}.\n"
            "Answer the card with the JSON object only.")}]
        errors: list[str] = []
        response = None
        api_error = None
        schema = None if self.client.provider == "anthropic" else SimGateAnswer
        for attempt in range(1, GATE_ATTEMPTS + 1):
            try:
                result = self.client.complete("sim_gate", system, messages, schema=schema)
            except (LLMSchemaError, LLMStopped) as e:
                if getattr(e, "result", None) is not None:
                    self._record_usage(e.result, turn=self.turn)
                errors = [f"{type(e).__name__}: {e}"]
                messages = messages + [{"role": "assistant", "content": getattr(e, "raw_text", "") or "(no answer)"},
                                       {"role": "user", "content": self._retry_note(errors)}]
                continue
            except api_errors() as e:              # not retried here: the client's retry policy already ran
                api_error = f"{type(e).__name__}: {e}"[:1000]
                break
            self._record_usage(result, turn=self.turn)
            if schema is None:                     # anthropic: the reply text, parsed and checked here
                try:
                    ans = SimGateAnswer.model_validate_json(FENCE_RE.sub("", result.text.strip()))
                except ValidationError as e:
                    errors = [f"the reply isn't a gate answer in the reply format: {err['loc']}: {err['msg']}"
                              for err in e.errors()[:3]]
                    messages = messages + [{"role": "assistant", "content": result.text or "(no answer)"},
                                           {"role": "user", "content": self._retry_note(errors)}]
                    continue
            else:
                ans = result.parsed
            note = first_sentence(ans.note)
            try:
                response = GateResponse(gate_id=gate.gate_id, action=ans.action, edits=ans.edits,
                                        note=note, responder="sim")
                errors = response_errors(response, gate)
            except ValidationError as e:
                response, errors = None, [f"{err['loc']}: {err['msg']}" for err in e.errors()]
            if not errors:
                if note != " ".join(ans.note.split()):
                    self.recorder.event("sim_gate_fix", gate_id=gate.gate_id, fixes=["note cut to its first sentence"])
                break
            response = None
            messages = messages + [{"role": "assistant", "content": result.text},
                                   {"role": "user", "content": self._retry_note(errors)}]
        if api_error is not None:
            self.recorder.event("sim_gate_fallback", gate_id=gate.gate_id, reason="api_error",
                                attempts=attempt, errors=[api_error])
            response = GateResponse(gate_id=gate.gate_id, action="approve", responder="sim")
        elif response is None:
            self.recorder.event("sim_gate_fallback", gate_id=gate.gate_id, reason="invalid",
                                attempts=GATE_ATTEMPTS, errors=errors)
            response = GateResponse(gate_id=gate.gate_id, action="approve", responder="sim")
        else:
            # SG2-SG9. A broken rule is never retried: the note would have to name it.
            problems = rule_errors(
                gate, response,
                said=[text for who, text in self.transcript if who == RESEARCHER],
                future=[msg for after, msg in sorted(self.followups.items()) if after >= self.turn],
                earlier_cards=[text for who, text in self.transcript if who == CARD])
            if problems:
                self.recorder.event("sim_gate_fallback", gate_id=gate.gate_id, reason="rules",
                                    attempts=attempt, errors=problems)
                response = GateResponse(gate_id=gate.gate_id, action="approve", responder="sim")
        self.transcript.append((CARD, gate.text))
        self.transcript.append((CARD_ANSWER, describe_answer(response)))
        return response

    @staticmethod
    def _retry_note(errors: list[str]) -> str:
        return ("That gate answer isn't valid: " + "; ".join(errors[:5])
                + ". Answer the same gate again, using only its allowed actions, edit ops and ids.")


def describe_answer(response: GateResponse) -> str:
    if response.action == "approve":
        return "approve" + (f" ({response.note})" if response.note else "")
    edits = json.dumps([e.model_dump(mode="json", exclude_none=True) for e in response.edits])
    return f"edit: {edits}" + (f" ({response.note})" if response.note else "")
