# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""Guardian's context window is a setting, and a text that does not fit it is refused, never judged in part (1.48.0)."""
import pytest

from k9_aif_abb.k9_governance import guardian_governance as gg
from k9_aif_abb.k9_governance import guardian_model as gm


class Reply:
    def __init__(self, status=200, text="<score> no </score>"):
        self.status_code, self.ok, self.text = status, status < 400, text

    def json(self):
        return {"message": {"content": self.text}}


@pytest.fixture
def sent(monkeypatch):
    gg.clear_safe_cache()
    bodies = []
    monkeypatch.setattr(gm.requests, "post", lambda url, json=None, timeout=None: bodies.append(json) or Reply())
    yield bodies
    gg.clear_safe_cache()


def _guardian(**settings):
    return gg.GuardianGovernance({"governance": {"guardian": settings}})


@pytest.mark.parametrize("value", [8192, "8192"])
def test_the_window_reaches_every_input_and_output_call(sent, value):
    guardian = _guardian(num_ctx=value)
    guardian.pre_process({"query": "Hail damaged the roof."})
    guardian.post_process("the reply")
    assert len(sent) == 1 + len(gm.OUTPUT_RULES)
    assert {body["options"]["num_ctx"] for body in sent} == {8192}


@pytest.mark.parametrize("settings", [{}, {"num_ctx": None}, {"num_ctx": ""}])
def test_unset_leaves_the_window_to_the_server(sent, settings):
    _guardian(**settings).pre_process({"query": "a"})
    assert "num_ctx" not in sent[0]["options"]


def test_the_server_is_always_told_not_to_cut_the_text(sent):
    _guardian().pre_process({"query": "a"})
    _guardian(num_ctx=8192).pre_process({"query": "b"})
    assert [body["truncate"] for body in sent] == [False, False]


def test_a_text_that_does_not_fit_is_blocked(monkeypatch):
    gg.clear_safe_cache()
    monkeypatch.setattr(gm.requests, "post", lambda *a, **k: Reply(400, "request (3848 tokens) exceeds the available context size"))
    assert gm.judge("http://x", "m", "rule", "text")[:2] == (
        "UNAVAILABLE", "guardian HTTP 400: request (3848 tokens) exceeds the available context size")
    with pytest.raises(PermissionError):
        _guardian(num_ctx=8192).pre_process({"query": "a long text"})


def test_a_window_smaller_than_a_chunk_is_refused_at_start():
    with pytest.raises(ValueError, match="num_ctx"):
        _guardian(num_ctx=2000)
