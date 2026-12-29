# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""Unreleased (1.51.0): each of Guardian's output checks is named in its trace event, as the input checks are.
Before, every output call was ``guardian_post``, so a record such as K9X Signals could only say "unsafe output"
for both rules, and one agent's output looked like the same check made twice."""

import pytest

from k9_aif_abb.k9_governance import guardian_governance as gg
from k9_aif_abb.k9_governance import guardian_model
from k9_aif_abb.k9_governance.guardian_governance import GuardianGovernance
from k9_aif_abb.k9_governance.guardian_model import OUTPUT_RULES
from k9_aif_abb.k9_utils import trace_events


class FakeResp:
    ok, status_code = True, 200

    def json(self):
        return {"message": {"content": "<score> no </score>"}}


@pytest.fixture
def events(monkeypatch):
    gg._SAFE_CACHE.clear()
    monkeypatch.setattr(guardian_model.requests, "post", lambda url, json=None, timeout=None: FakeResp())
    seen = []
    trace_events.add_trace_sink(seen.append, "test_guardian_names")
    yield seen
    trace_events.remove_trace_sink("test_guardian_names")
    gg._SAFE_CACHE.clear()


def _guardian_calls(seen):
    return [e["task_type"] for e in seen if e.get("type") == "LLMCall" and e.get("router") == "GuardianGovernance"]


def test_each_output_check_names_its_rule(events):
    GuardianGovernance(config={}).post_process({"output": "The claim is for $2,500."}, {"component": "AuditAgent"})
    assert sorted(_guardian_calls(events)) == sorted(f"guardian_post:{name}" for name in OUTPUT_RULES)


def test_the_input_check_keeps_its_name(events):
    GuardianGovernance(config={}).pre_process({"query": "Please pay my claim."}, {"component": "AuditAgent"})
    assert _guardian_calls(events) == ["guardian_pre"]
