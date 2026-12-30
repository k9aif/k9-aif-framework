# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
Resuming a paused flow only on a decision a person really took, once (1.53.0).

``hil_decision`` (the person's decision) and ``_k9_resume`` (where the flow continues) travel in the resumed
payload. An Orchestrator uses them only when they match the case it recorded when the flow paused: the
``hil_pending`` row in the state store it shares with the Router, with the decision the Router stored when the reply
came in. Then:

- the resumed payload is the recorded one, so nothing about the case can change on the way;
- an approval is not older than ``routing.hil.decision_valid_hours`` (72); a rejection always counts;
- it is used once. A flow that fails may run again on it, until a step it approved (``approved_by``) has started.

Anything else is refused (``PermissionError``) in every environment. ``BaseOrchestrator`` runs this around every
``execute_flow()`` and in ``execute_squads()``.
"""

from __future__ import annotations

import contextvars
import json
import logging
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, Optional

from k9_aif_abb.k9_utils.trace_events import stopped

log = logging.getLogger(__name__)

DECISION, RESUME = "hil_decision", "_k9_resume"
_STORE_METHODS = ("get_hil_pending", "claim_hil_use", "release_hil_use", "spend_hil_use")


class _Case:
    """The recorded case the flow on this call path resumes."""

    def __init__(self, cid: str, decision: Any, store: Any):
        self.cid, self.decision, self.store, self.spent = cid, decision, store, False

    def spend(self) -> None:
        if not self.spent:
            if not self.store.spend_hil_use(self.cid):
                raise _refused("BaseSquad", "this approval was already used")
            self.spent = True


_CASE: contextvars.ContextVar = contextvars.ContextVar("k9_resumed_case", default=None)


def _refused(layer: str, why: str) -> BaseException:
    log.error("[%s] a request that resumes on a person's decision was refused: %s", layer, why)
    return stopped(PermissionError(f"[{layer}] resume refused: {why}"), "HILResumeCheck")


def _same(a: Any, b: Any) -> bool:
    """Equal once both are read as JSON, as the store and the bus keep them."""
    try:
        return json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return False


def _decided_at(row: Dict[str, Any], decision: Dict[str, Any]) -> Optional[datetime]:
    """When the person decided (UTC); when the Router recorded it, if the reply doesn't say."""
    try:
        at = datetime.fromisoformat(str(decision.get("decided_at") or "").replace("Z", "+00:00"))
    except ValueError:
        at = row.get("resuming_at")
    if at is None:
        return None
    return at.astimezone(timezone.utc) if at.tzinfo else at.replace(tzinfo=timezone.utc)


def _open_case(orchestrator: Any, decision: Any):
    """``(case, recorded payload)`` for a decision that may be used now; raises otherwise."""
    layer = orchestrator.layer
    cid = decision.get("correlation_id") if isinstance(decision, dict) else None
    store = orchestrator.hil_state_store or getattr(orchestrator._get_hil_orchestrator(), "state_store", None)
    if store is None or any(not hasattr(store, m) for m in _STORE_METHODS):
        raise _refused(layer, "no HIL state store to check the decision against (hil_state_store=, a RoutingStateStore "
                              "shared with the Router)")
    row = store.get_hil_pending(cid) if cid else None
    if not row or row.get("status") not in ("resuming", "resolved") or not _same(row.get("decision"), decision):
        raise _refused(layer, "the decision in this request matches no case waiting for a person")
    hil = ((orchestrator.config or {}).get("routing") or {}).get("hil") or {}
    at, hours = _decided_at(row, decision), float(hil.get("decision_valid_hours", 72))
    if decision.get("action") == "complete" and (at is None or (datetime.now(timezone.utc) - at).total_seconds() > hours * 3600):
        raise _refused(layer, f"the approval is older than {hours:g} hours")
    if not store.claim_hil_use(cid, float(hil.get("run_lease_seconds", 3600))):
        raise _refused(layer, "this decision was already used, or its flow is still running")
    return _Case(cid, decision, store), row.get("payload") or {}


@contextmanager
def resumed_flow(orchestrator: Any, payload: Any) -> Iterator[Any]:
    """``payload``, safe to run. One that resumes nothing comes back as it is (a ``_k9_resume`` without a decision is
    dropped); one that resumes a case comes back as recorded, and the decision is used up when the flow completes."""
    if not isinstance(payload, dict) or (DECISION not in payload and RESUME not in payload):
        yield payload
        return
    if DECISION not in payload:
        yield {k: v for k, v in payload.items() if k != RESUME}
        return
    decision, current = payload[DECISION], _CASE.get()
    if current is not None and _same(current.decision, decision):
        yield payload          # checked further up this call path; the orchestrator may have cleaned it since
        return
    case, recorded = _open_case(orchestrator, decision)
    token = _CASE.set(case)
    try:
        yield {**{k: v for k, v in payload.items() if k != RESUME}, **recorded, DECISION: decision}
        case.spend()
    finally:
        _CASE.reset(token)
        if not case.spent:
            case.store.release_hil_use(case.cid)


def spend_current_decision() -> None:
    """A step the decision approved is about to run: from here on the decision can't start it again."""
    case = _CASE.get()
    if case is not None:
        case.spend()
