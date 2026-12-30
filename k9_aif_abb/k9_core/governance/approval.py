# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
An approval at the point of execution (1.53.0): what was approved is what runs, once.

- A squad step with ``approved_by`` runs inside ``approval_scope()``, opened by ``BaseSquad`` on the rules step's
  decision. An agent class with ``requires_approval = True`` (or ``requires_approval: true`` in its config) is refused
  anywhere else: called directly, from another agent, or by a flow that forgot ``approved_by``.
- ``require_approved(action, **details)``, called by the code that moves the money right before it does, lets exactly
  the approved transaction through, once. The transaction is the rules step's ``output["approved"]``
  (``rules_agent.approves``, or set by a ``BaseRulesAgent``); every field must be there and equal.
"""

from __future__ import annotations

import contextvars
import threading
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Iterator, Optional

from k9_aif_abb.k9_utils.trace_events import stopped

_ACTIVE: contextvars.ContextVar = contextvars.ContextVar("k9_active_approval", default=None)


class Approval:
    """One rules decision that lets one step run."""

    def __init__(self, step: str, decision: str, transaction: Optional[Dict[str, Any]] = None):
        self.step, self.decision = step, decision
        self.transaction = dict(transaction) if isinstance(transaction, dict) and transaction else None
        self._used, self._lock = False, threading.Lock()

    def take(self) -> bool:
        """True for the first caller only."""
        with self._lock:
            first, self._used = not self._used, True
            return first


@contextmanager
def approval_scope(approval: Approval) -> Iterator[Approval]:
    token = _ACTIVE.set(approval)
    try:
        yield approval
    finally:
        _ACTIVE.reset(token)


def active_approval() -> Optional[Approval]:
    return _ACTIVE.get()


def _refuse(message: str) -> BaseException:
    return stopped(PermissionError(message), "ApprovalGate", "approved transaction")


def _equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool) or a is None or b is None:
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float, Decimal)) and isinstance(b, (int, float, Decimal)):
        try:
            return Decimal(str(a)) == Decimal(str(b))
        except InvalidOperation:
            return False
    return type(a) is type(b) and a == b


def require_approved(action: str, **details: Any) -> Dict[str, Any]:
    """The approved transaction, when ``details`` is exactly it and it has not run yet; else ``PermissionError``.
    The message names the fields that differ, never their values."""
    approval = _ACTIVE.get()
    if approval is None:
        raise _refuse(f"{action} refused: not inside a step the rules approved")
    if approval.transaction is None:
        raise _refuse(f"{action} refused: {approval.step!r} approved no transaction (rules_agent.approves)")
    wrong = sorted(k for k in {*approval.transaction, *details}
                   if k not in details or k not in approval.transaction
                   or not _equal(approval.transaction[k], details[k]))
    if wrong:
        raise _refuse(f"{action} refused: not the approved transaction ({', '.join(wrong)} differ)")
    if not approval.take():
        raise _refuse(f"{action} refused: this approval was already used")
    return dict(approval.transaction)


def refuse_unapproved(agent: Any) -> None:
    """``BaseAgent``'s governed execution calls this before an agent runs."""
    needs = getattr(type(agent), "requires_approval", False) or (getattr(agent, "config", None) or {}).get(
        "requires_approval")
    if needs and _ACTIVE.get() is None:
        raise _refuse(f"{type(agent).__name__} runs only in a flow step with approved_by: refused")
