# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
What governance decided inside an agent's own run stays decided (1.53.0).

Governance around an agent's ``execute()`` runs outside its code. Some checks run inside it: on a model call
(``governance.scope: per_call``, the words in a picture), or in another agent it calls. Their block
(``PermissionError``) or hold (``RequiresHIL``) is noted here, and ``BaseAgent``'s governed execution raises it again
when the agent's code caught it and carried on. The tool gate does the same for a held tool call.
"""

from __future__ import annotations

import contextvars
from contextlib import contextmanager
from typing import Any, Iterator, List, Optional

_RUN: contextvars.ContextVar = contextvars.ContextVar("k9_agent_run", default=None)


class AgentRun:
    """One governed agent call, and the blocks and holds governance raised inside it."""

    def __init__(self, parent: Optional["AgentRun"] = None):
        self.parent = parent
        self.decided: List[BaseException] = []

    def note(self, exc: BaseException) -> None:
        run: Optional[AgentRun] = self
        while run is not None:
            if exc not in run.decided:
                run.decided.append(exc)
            run = run.parent

    def surface(self, error: Optional[BaseException] = None) -> None:
        """Raise what governance decided when the agent's code did not let it through. ``error`` is what the
        agent raised instead, if anything: a block stands for a hold, never a hold for a block."""
        blocks = [e for e in self.decided if isinstance(e, PermissionError)]
        if not self.decided or isinstance(error, PermissionError) or (error is not None and not blocks
                                                                      and _is_hold(error)):
            return
        raise (blocks or self.decided)[0] from (error if error not in self.decided else None)


def _is_hold(exc: BaseException) -> bool:
    from k9_aif_abb.k9_core.orchestration.hil_signal import RequiresHIL
    return isinstance(exc, RequiresHIL)


def start_run():
    """A new agent run on this call path: ``(run, token)``; end it with ``end_run(token)``."""
    run = AgentRun(_RUN.get())
    return run, _RUN.set(run)


def enter(run: AgentRun):
    return _RUN.set(run)


def end_run(token) -> None:
    _RUN.reset(token)


def note_hold_in_caller(run: AgentRun, exc: BaseException) -> None:
    """A hold leaving a nested agent call belongs to the agent that made the call too."""
    if run.parent is not None and _is_hold(exc):
        run.parent.note(exc)


@contextmanager
def governance_decides() -> Iterator[None]:
    """Around a governance check that runs inside an agent's own code: a block or a hold it raises is noted."""
    try:
        yield
    except Exception as exc:
        run: Any = _RUN.get()
        if run is not None and (isinstance(exc, PermissionError) or _is_hold(exc)):
            run.note(exc)
        raise
