# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""1.50.0: every tool a connector runs is on the trace bus (``ToolCall``).

Property: a sink (K9X Signals) sees every tool call that ran, whoever made it (the model or the
application's own code), once each, with the tool, the connector's name, the time and whether it
answered; never the arguments or the answer. A default callback sees no new traffic.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Dict

import pytest

from k9_aif_abb.k9_core.integration.base_connector import BaseConnector
from k9_aif_abb.k9_core.signals.base_signal_sink import BaseSignalSink
from k9_aif_abb.k9_core.tools.tool_gate_context import ACTIVE_GATE, DISPATCHING
from k9_aif_abb.k9_utils import trace_events
from k9_aif_abb.k9_utils.trace_events import add_trace_sink, register_trace_callback, remove_trace_sink, trace_scope


class BankConnector(BaseConnector):
    async def call_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        if tool_name == "broken":
            raise ConnectionError("server at 10.0.0.5 refused account 12345678")
        return {"balance": 4300.0, "account": arguments.get("account")}


@pytest.fixture
def sink(monkeypatch):
    got = []
    monkeypatch.setattr(trace_events, "_trace_callback", None)
    add_trace_sink(got.append, "test")
    yield got
    remove_trace_sink("test")


def _tool_calls(events):
    return [e for e in events if e["type"] == "ToolCall"]


def test_a_call_is_recorded_once_with_no_arguments_or_answer(sink):
    conn = BankConnector(name="abc-bank")
    with trace_scope("job-1"):
        out = asyncio.run(conn.call_tool("bank_get_account", {"account": "12345678"}))
    assert out["balance"] == 4300.0
    [ev] = _tool_calls(sink)
    assert ev["tool"] == "bank_get_account" and ev["connector"] == "abc-bank" and ev["ok"] is True
    assert ev["trace_id"] == "job-1" and isinstance(ev["latency_ms"], int)
    assert "12345678" not in repr(ev) and "4300" not in repr(ev)


def test_a_failed_call_says_what_kind_of_failure_never_the_message(sink):
    conn = BankConnector(name="abc-bank")
    with pytest.raises(ConnectionError):
        asyncio.run(conn.call_tool("broken", {"account": "12345678"}))
    [ev] = _tool_calls(sink)
    assert ev["ok"] is False and ev["error_type"] == "ConnectionError"
    assert "10.0.0.5" not in repr(ev) and "12345678" not in repr(ev)


def test_a_gated_call_counts_once_where_it_runs(sink):
    conn = BankConnector(name="abc-bank")

    class Dispatcher:
        async def propose(self, call, connector, session):
            token = DISPATCHING.set(True)
            try:
                return await connector.call_tool(call.tool_name, call.arguments)
            finally:
                DISPATCHING.reset(token)

    async def run():
        token = ACTIVE_GATE.set(SimpleNamespace(dispatcher=Dispatcher(), request_id="r", agent_id="a"))
        try:
            return await conn.call_tool("bank_get_account", {"account": "1"})
        finally:
            ACTIVE_GATE.reset(token)

    asyncio.run(run())
    assert len(_tool_calls(sink)) == 1


def test_the_default_callback_gets_no_tool_calls(monkeypatch):
    got = []
    monkeypatch.setattr(trace_events, "_trace_callback", None)
    register_trace_callback(got.append)
    asyncio.run(BankConnector(name="abc-bank").call_tool("bank_get_account", {}))
    assert got == []


def test_a_metadata_sink_keeps_the_tool_and_connector():
    class Keep(BaseSignalSink):
        def write(self, event):
            pass

    s = Keep({"capture": "metadata"})
    try:
        kept = s.prepare({"type": "ToolCall", "tool": "bank_list_payees", "connector": "abc-bank",
                          "latency_ms": 12, "ok": True, "error_type": "ConnectionError"})
    finally:
        s.close()
    assert kept == {"type": "ToolCall", "tool": "bank_list_payees", "connector": "abc-bank",
                    "latency_ms": 12, "ok": True, "error_type": "ConnectionError"}
