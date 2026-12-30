# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
What a squad enforces between its steps (1.53.0). An agent can ask for a person; it can't skip or override a review.

- **An agent asks for a review in its result**: ``requires_hil``, at the top of the result or in its ``output`` (a
  dict or JSON text): ``true``, the reason as text, or ``{reason, priority}``. The squad raises
  ``RequiresHIL`` before the next step runs; the queue is the flow step's ``hil_queue``, never the agent's choice. ``false`` asks for nothing and clears nothing: every other check stands.
- **A step whose answer is needed**: ``review_answer: required`` on the flow step. No usable answer is a hold.
- **A step that needs an approval**: ``approved_by: <result_key>`` names the rules step (a ``BaseRulesAgent``, never a
  model) whose decision lets it run. The decision is read from the squad's own record of its steps, never from the
  payload. Another decision (``decline``) skips the step; none at all stops the flow.
- **Results belong to the squad**: each agent gets its own copy of what earlier steps returned.
"""

from __future__ import annotations

import copy
import difflib
from typing import Any, Dict, List, Optional, Tuple

from k9_aif_abb.k9_core.governance.approval import Approval
from k9_aif_abb.k9_core.orchestration.hil_signal import RequiresHIL
from k9_aif_abb.k9_utils.step_outputs import parse_json_text
from k9_aif_abb.k9_utils.trace_events import stopped

ASK = "requires_hil"
CONTROLS = ("review_answer", "approved_by", "hil_queue")
APPROVING = ("allow", "approved")
_NO = {"false", "no", "0"}
_YES = {"true", "yes", "1"}


def own_copy(value: Any, _seen: Optional[Dict[int, Any]] = None) -> Any:
    """``value`` with every dict, list and set in it copied; other objects (text, numbers, clients) are shared."""
    seen = {} if _seen is None else _seen
    if id(value) in seen:
        return seen[id(value)]
    if isinstance(value, dict):
        out = seen[id(value)] = {} if type(value) is dict else copy.copy(value)
        for k, v in value.items():
            out[k] = own_copy(v, seen)
        return out
    if type(value) is list:
        out = seen[id(value)] = []
        out.extend(own_copy(v, seen) for v in value)
        return out
    if type(value) is tuple:
        return tuple(own_copy(v, seen) for v in value)
    if type(value) is set:
        return set(value)
    return value


def _answer(result: Any) -> Tuple[bool, Any]:
    """``(answered, value)``: what an agent's result says about needing a person. Asking wins over not asking."""
    places = [result] if isinstance(result, dict) else []
    places.append(parse_json_text(result.get("output") if isinstance(result, dict) else result))
    found = [p[ASK] for p in places if isinstance(p, dict) and p.get(ASK) is not None]
    return bool(found), next((v for v in found if _wants(v)), found[0] if found else None)


def _wants(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip()) and value.strip().lower() not in _NO
    return value is not False and value != 0


def requested_review(result: Any, step: Dict[str, Any], agent_name: str) -> Optional[RequiresHIL]:
    """The hold this step's result calls for, or None."""
    answered, value = _answer(result)
    if isinstance(value, str) and not value.strip():
        answered = False
    if answered and _wants(value):
        said = value if isinstance(value, dict) else {}
        reason = said.get("reason") or (value if isinstance(value, str) and value.strip().lower() not in _YES else "")
        text = str(reason or f"{agent_name} asked for a person to review this")[:480]
        priority = said.get("priority") if said.get("priority") in ("low", "medium", "high", "critical") else "high"
        return stopped(RequiresHIL(text, priority=priority, queue=step.get("hil_queue"),
                                   context={"raised_by": agent_name, "requested": True}), agent_name, "asked for a review")
    if not answered and step.get("review_answer") == "required":
        return stopped(RequiresHIL(f"{agent_name} gave no usable answer on whether a person is needed", priority="high",
                                   queue=step.get("hil_queue"), context={"raised_by": agent_name, "requested": False}),
                       agent_name, "no answer")
    return None


def misspelled(step: Dict[str, Any]) -> List[Tuple[str, str]]:
    """``(field, control meant)``: a misspelled control would otherwise be a control that is off, silently."""
    found = [(key, difflib.get_close_matches(str(key).lower().replace("-", "_"), CONTROLS, 1, 0.8))
             for key in step if key not in CONTROLS]
    return [(key, meant[0]) for key, meant in found if meant]


def check_flow(squad_id: str, flow: List[Dict[str, Any]], agents: Dict[str, Any]) -> None:
    """A mistake in ``review_answer`` or ``approved_by`` stops the squad before its first step."""
    from k9_aif_abb.k9_core.governance.base_rules_agent import BaseRulesAgent
    earlier: Dict[str, str] = {}
    for i, step in enumerate(flow):
        where = f"[{squad_id}] flow step {i + 1} ({step['agent']})"
        for key, meant in misspelled(step):
            raise ValueError(f"{where}: unknown field {key!r}; did you mean {meant!r}?")
        if step.get("review_answer") not in (None, "required"):
            raise ValueError(f"{where}: review_answer must be 'required' or left out, got {step['review_answer']!r}")
        if "approved_by" in step:
            name, _ = approval_of(step)
            if name not in earlier:
                raise ValueError(f"{where}: approved_by names {name!r}, which is no earlier step's result_key")
            agent = agents.get(earlier[name])
            if agent is not None and not isinstance(agent, BaseRulesAgent):
                raise ValueError(f"{where}: approved_by must name a rules step (a BaseRulesAgent such as "
                                 f"K9RulesAgent); {earlier[name]} is not one")
        key = step.get("result_key", step["agent"])
        if key in earlier and any(approval_of(s)[0] == key for s in flow if "approved_by" in s):
            raise ValueError(f"{where}: two steps write {key!r}, which approves another step")
        earlier[key] = step["agent"]


def approval_of(step: Dict[str, Any]) -> Tuple[Any, Tuple[str, ...]]:
    """``approved_by: rules`` or ``approved_by: {step: rules, decisions: [allow, approved]}``."""
    cfg = step["approved_by"]
    if isinstance(cfg, dict):
        decisions = cfg.get("decisions") or APPROVING
        return cfg.get("step"), tuple([decisions] if isinstance(decisions, str) else decisions)
    return cfg, APPROVING


def approval_for(squad_id: str, step: Dict[str, Any], results: Dict[str, Any]) -> Optional[Approval]:
    """The rules step's approval of this one, with the transaction it approved. None when it decided otherwise;
    ``PermissionError`` when it decided nothing (it was skipped, or its result has no decision)."""
    name, decisions = approval_of(step)
    output = (results.get(name) or {}).get("output") if isinstance(results.get(name), dict) else None
    decision = output.get("decision") if isinstance(output, dict) else None
    if not decision or not isinstance(decision, str):
        raise stopped(PermissionError(f"[{squad_id}] {step['agent']} needs an approval from {name!r}, which gave no "
                                      "decision: not run"), "BaseSquad", "approved_by")
    return Approval(name, decision, own_copy(output.get("approved"))) if decision in decisions else None
