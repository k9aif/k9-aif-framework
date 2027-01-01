# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
Claude Agent SDK adapter: k9x Shield's ToolArgumentCheck reads the arguments of every tool call.

Property: a tool call whose arguments hold a dangerous pattern, at any depth, is denied to the SDK
before the tool runs, and an ordinary call is allowed.
"""

from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("claude_agent_sdk")

from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny, ToolPermissionContext

from k9_aif_abb.k9_adapters.claude_agent_sdk.claude_agent_sdk_orchestrator_adapter import (
    ClaudeAgentSDKOrchestratorAdapter,
)
from k9_aif_abb.k9_adapters.tool_capability import ToolCapability
from k9_aif_abb.k9_security.vulnerability.shield_governance import ShieldGovernance

CONFIG = {"security": {"shield": {"enabled": True, "ingress": {"checks": ["PromptInjectionCheck"]},
                                  "egress": {"checks": ["ToolArgumentCheck"]}}}}


def _decide(arguments):
    """What the adapter answers when the SDK asks whether this tool call may run."""
    async def handler(args):
        return "ok"

    tool = ToolCapability(name="lookup", description="Look something up", input_schema={"q": str}, handler=handler)
    adapter = ClaudeAgentSDKOrchestratorAdapter(capabilities=[tool], config=CONFIG,
                                                governance=ShieldGovernance(CONFIG))
    options = adapter._build_options()
    return asyncio.run(options.can_use_tool("mcp__k9x_adapter_tools__lookup", arguments, ToolPermissionContext()))


@pytest.mark.parametrize("arguments", [
    {"q": "$(rm -rf /)"},
    {"q": "x'; DROP TABLE claims"},
    {"filter": {"paths": ["../../../etc/passwd"]}},
    {"url": "http://169.254.169.254/latest/meta-data"},
])
def test_dangerous_arguments_are_denied(arguments):
    decision = _decide(arguments)
    assert isinstance(decision, PermissionResultDeny)
    assert "ToolArgumentCheck" in decision.message


def test_an_ordinary_call_is_allowed():
    assert isinstance(_decide({"q": "claim 1042"}), PermissionResultAllow)
