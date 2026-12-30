# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""For tests that resume a flow: the case as the Orchestrator records it and the Router decides it. Since 1.53.0 an
Orchestrator refuses a decision that has no such case."""
import os
import tempfile

from k9_aif_abb.k9_storage.routing_state_store import RoutingStateStore
from k9_aif_abb.k9_storage.sqlite_database_storage import SQLiteDatabaseStorage


def new_store():
    """A store of its own, in a file: SQLite's ``:memory:`` is another database in every thread."""
    return RoutingStateStore(SQLiteDatabaseStorage(db_path=os.path.join(tempfile.mkdtemp(), "hil.db")))


def decided(store, payload, decision, cid="case-1"):
    """Record ``payload`` as a paused flow, let the Router's claim store ``decision``; returns what it re-routes."""
    decision = {**decision, "correlation_id": cid}
    store.record_hil_pending(correlation_id=cid, orchestrator_module="", orchestrator_class="", reply_to="hil.replies.x",
                             payload=payload)
    assert store.begin_hil_resume(cid, decision)
    return {**payload, "hil_decision": decision}
