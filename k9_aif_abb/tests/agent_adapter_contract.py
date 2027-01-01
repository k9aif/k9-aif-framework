# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
What every agent adapter must prove: the contract tests of ``BaseAgentAdapter``.

Subclass ``AgentAdapterContract`` in your test module, name it ``Test...`` and write ``adapter()``. The tests then
run against your adapter and your agent framework::

    class TestMyAdapter(AgentAdapterContract):
        def adapter(self, world, **kwargs):
            # an agent that asks for world.tool once, with {"q": "7"}, and then answers "done"
            return MyOrchestratorAdapter(..., **kwargs)

``adapter()`` uses ``world.tool`` (async) or ``world.sync_tool`` as the tool ``lookup``, and calls ``world.began()``
when the agent framework starts. Use the real SDK over a scripted model, not a stand-in for the SDK: what is being
tested is that the SDK asks.
"""

from __future__ import annotations

import asyncio

import pytest

from k9_aif_abb.k9_core.orchestration.base_agent_adapter import COVERAGE_POINTS, BaseAgentAdapter, Coverage
from k9_aif_abb.k9_core.orchestration.hil_signal import RequiresHIL
from k9_aif_abb.k9_security.zero_trust.decisions import TrustDecision

CALLER = {"prompt": "go", "message": "go", "principal_id": "u1", "roles": ["clerk"]}


class Governance:
    """Approves everything except the point named in ``refuse``; records every point in ``world.log``."""

    def __init__(self, world, refuse=None):
        self.world, self.refuse = world, refuse

    def _at(self, stage, payload, ctx):
        ctx = ctx or {}
        point = ctx.get("checkpoint")
        if point is None and str(ctx.get("component", "")).startswith("tool:"):     # a marked tool
            point = "tool_call" if isinstance(payload, dict) and "tool_arguments" in payload else "tool_result"
        self.world.log.append(point)
        if point == "tool_call":
            self.world.asked.append(payload["tool_name"])
        if point == self.refuse or f"{point}:{stage}" == self.refuse:
            raise PermissionError(f"refused at {point}")
        return payload

    def pre_process(self, payload, ctx=None):
        return self._at("pre", payload, ctx)

    def post_process(self, payload, ctx=None):
        return self._at("post", payload, ctx)


class Guard:
    """Zero Trust that denies one kind of action and records who asked."""

    def __init__(self, deny=None):
        self.deny, self.seen = deny, []

    def evaluate(self, context):
        self.seen.append((context.action_type, context.identity.principal_id))
        if self.deny and context.action_type == self.deny:
            return TrustDecision.deny(reason="not this one")
        return TrustDecision.allow(reason="ok")


class World:
    def __init__(self):
        self.log, self.asked, self.ran, self.starts, self.error = [], [], [], 0, None

    def began(self):
        self.starts += 1

    def sync_tool(self, args):
        self.log.append("tool runs")
        self.ran.append(dict(args))
        if self.error:
            raise self.error
        return "claim found"

    async def tool(self, args):
        return self.sync_tool(args)


class AgentAdapterContract:
    """See the module docstring."""

    def adapter(self, world, **kwargs) -> BaseAgentAdapter:
        raise NotImplementedError

    @pytest.fixture
    def world(self):
        return World()

    def build(self, world, refuse=None, **kwargs):
        kwargs.setdefault("governance", Governance(world, refuse))
        return self.adapter(world, **kwargs)

    def needs(self, adapter, point, *levels):
        if adapter.covers()[point] not in (levels or (Coverage.COVERED,)):
            pytest.skip(f"{type(adapter).__name__} states {point}: {adapter.covers()[point].value}")

    # ── the run ──

    def test_it_states_what_it_covers(self, world):
        adapter = self.build(world)
        assert isinstance(adapter, BaseAgentAdapter)
        assert set(COVERAGE_POINTS) < set(adapter.covers())

    def test_every_step_is_checked_in_order(self, world):
        adapter = self.build(world)
        adapter.execute_flow(dict(CALLER))
        assert world.starts and world.ran == [{"q": "7"}]
        assert world.log[0] == "ingress" and world.log[-1] == "egress"
        ran = world.log.index("tool runs")
        if adapter.covers()["tool_calls"] is not Coverage.NOT_COVERED:
            assert "tool_call" in world.log[:ran] and set(world.asked) == {"lookup"}
        if adapter.covers()["tool_results"] is not Coverage.NOT_COVERED:
            assert "tool_result" in world.log[ran:]

    def test_a_refused_request_never_starts_the_agent(self, world):
        with pytest.raises(PermissionError, match="refused at ingress"):
            self.build(world, refuse="ingress").execute_flow(dict(CALLER))
        assert not world.starts and not world.ran

    def test_zero_trust_denial_never_starts_the_agent(self, world):
        guard = Guard(deny="execute_flow")
        with pytest.raises(PermissionError, match="Zero Trust"):
            self.build(world, enable_zero_trust=True, zero_trust_guard=guard).execute_flow(dict(CALLER))
        assert not world.starts and not world.ran and guard.seen == [("execute_flow", "u1")]

    def test_a_refused_answer_is_not_returned(self, world):
        with pytest.raises(PermissionError, match="refused at egress"):
            self.build(world, refuse="egress").execute_flow(dict(CALLER))

    def test_the_agent_runs_only_inside_the_governed_flow(self, world):
        adapter = self.build(world)
        with pytest.raises(PermissionError, match="only inside execute_flow"):
            started = adapter.run_agent(dict(CALLER), dict(CALLER))
            asyncio.run(started)
        assert not world.starts and not world.ran

    def test_no_governance_is_refused_in_production(self, world, monkeypatch):
        adapter = self.build(world, governance=None)
        monkeypatch.setenv("K9_ENV", "production")
        with pytest.raises(PermissionError):
            adapter.execute_flow(dict(CALLER))
        assert not world.starts

    def test_it_runs_inside_an_event_loop(self, world):
        adapter = self.build(world)
        asyncio.run(asyncio.wait_for(adapter.execute_flow_async(dict(CALLER)), 90))
        assert world.ran and world.log[0] == "ingress" and world.log[-1] == "egress"

    # ── tool calls ──

    @pytest.mark.parametrize("stage", ["pre", "post"])
    def test_a_refused_tool_never_runs(self, world, stage):
        adapter = self.build(world, refuse=f"tool_call:{stage}")
        self.needs(adapter, "tool_calls")
        adapter.execute_flow(dict(CALLER))
        assert world.asked and not world.ran

    def test_zero_trust_decides_each_tool_call(self, world):
        guard = Guard(deny="agent_tool:lookup")
        adapter = self.build(world, enable_zero_trust=True, zero_trust_guard=guard)
        self.needs(adapter, "tool_calls")
        adapter.execute_flow(dict(CALLER))
        assert ("agent_tool:lookup", "u1") in guard.seen
        assert world.starts and not world.ran

    def test_a_marked_tool_never_runs_when_refused(self, world):
        adapter = self.build(world, refuse="tool_call")
        self.needs(adapter, "tool_calls", Coverage.MARKED_TOOLS)
        with pytest.raises(PermissionError, match="refused at tool_call"):
            adapter.execute_flow(dict(CALLER))
        assert not world.ran

    @pytest.mark.parametrize("error", [RequiresHIL("a person decides"), OSError("tool down")],
                             ids=["review", "failure"])
    def test_what_a_tool_raises_reaches_the_caller(self, world, error):
        adapter = self.build(world)
        self.needs(adapter, "human_review")
        world.error = error
        with pytest.raises(type(error)):
            adapter.execute_flow(dict(CALLER))
        assert len(world.ran) == 1 and "egress" not in world.log
