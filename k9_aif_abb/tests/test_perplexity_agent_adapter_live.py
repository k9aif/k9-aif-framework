# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
Live check of the Perplexity Agent API adapter: real calls, billed to the key's account
(a few thousand tokens of a low-cost model). The key is read from the environment or the repo's .env.
Run it directly, like the Claude adapter's live test:

    python k9_aif_abb/tests/test_perplexity_agent_adapter_live.py

Under pytest it is skipped unless K9_PERPLEXITY_LIVE=1, so a key left in .env does not bill every
run of the suite.

K9_PERPLEXITY_MODEL picks the model (default openai/gpt-6-luna). It checks what the scripted
tests can't: the API accepts the request and the replayed tool call, the model asks for the tool,
the reply holds no hosted tool output, and the model named in the reply is the one approved.
"""

import copy
import os
import sys
import traceback

import pytest

pytest.importorskip("perplexity")

from k9_aif_abb.k9_adapters.perplexity_agent import (  # noqa: E402
    K9PerplexityAgentAdapter,
    ToolCapability,
    perplexity_search_capability,
)
from k9_aif_abb.k9_security.vulnerability.shield_governance import ShieldGovernance  # noqa: E402
from k9_aif_abb.k9_utils import config_loader, trace_events  # noqa: E402,F401  (config_loader loads .env)
from k9_aif_abb.tests.test_perplexity_agent_adapter import CONFIG  # noqa: E402

pytestmark = [
    pytest.mark.skipif(os.environ.get("K9_PERPLEXITY_LIVE") != "1", reason="live, billed: set K9_PERPLEXITY_LIVE=1"),
    pytest.mark.skipif(not os.environ.get("PERPLEXITY_API_KEY"), reason="PERPLEXITY_API_KEY is not set"),
]


def _run(capability, question):
    config = copy.deepcopy(CONFIG)
    config["inference"]["llm_factory"]["models"]["pplx"]["model"] = os.environ.get(
        "K9_PERPLEXITY_MODEL", "openai/gpt-6-luna")
    events = []
    trace_events.register_trace_callback(events.append)
    try:
        result = K9PerplexityAgentAdapter(
            capabilities=[capability], config=config, governance=ShieldGovernance(config), max_turns=4,
            instructions="Use the tool to answer. Answer in one short sentence.").execute({"message": question})
    finally:
        trace_events.register_trace_callback(None)
    print(result)
    return result, events


def test_live_tool_round_trip():
    calls = []

    async def handler(args):
        calls.append(args)
        return {"order_id": args.get("order_id"), "status": "in transit", "depot": "Marietta"}

    result, events = _run(ToolCapability("order_status", "Status of an order", {"order_id": str}, handler),
                          "Which depot is order ORD-10042 at?")
    assert calls and calls[0]["order_id"] == "ORD-10042"
    assert "Marietta" in result["output_text"]
    assert any(e["type"] == "ToolCallScreen" and e["allowed"] for e in events)
    assert not [e for e in events if e["type"] == "ModelMismatch"]


def test_live_governed_search():
    result, _ = _run(perplexity_search_capability(max_results=2), "What is the capital of Australia? Search for it.")
    assert "Canberra" in result["output_text"]
    assert any(c["tool"] == "perplexity_search" for c in result["result"]["tool_calls"])


_STEPS = """
Real calls to the Perplexity Agent API, governed by Shield:

  1. Tool round trip: the request is checked, the K9 Model Router picks the model, the model asks
     for order_status, the call is checked, the tool runs, its result is checked, the model answers.
  2. Governed search: the same, with Perplexity's Search API as the tool.
"""


def main() -> int:
    print(_STEPS)
    if not os.environ.get("PERPLEXITY_API_KEY"):
        print("PERPLEXITY_API_KEY is not set (environment or .env): nothing was run")
        return 2
    failed = 0
    for check in (test_live_tool_round_trip, test_live_governed_search):
        print(f"\n=== {check.__name__} ===")
        try:
            check()
            print("PASS")
        except Exception:          # report every check, then exit non-zero
            failed += 1
            traceback.print_exc()
            print("FAIL")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
