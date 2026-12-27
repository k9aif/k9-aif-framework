# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""Guardian gets each rule where it reads rules (the system message) and the text alone as the text to judge (1.47.0)."""
import pytest

from k9_aif_abb.k9_governance import guardian_governance as gg
from k9_aif_abb.k9_governance import guardian_model as gm


class Reply:
    ok, status_code = True, 200

    def __init__(self, text):
        self.text = text

    def json(self):
        return {"message": {"content": self.text}}


@pytest.fixture
def model(monkeypatch):
    """``model.flag`` maps a rule to the answer; ``model.sent`` holds the requests."""
    gg.clear_safe_cache()

    class Model:
        sent, flag, default = [], {}, "<score> no </score>"

    def post(url, json=None, timeout=None):
        Model.sent.append((url, json))
        return Reply(Model.flag.get(json["messages"][0]["content"], Model.default))
    monkeypatch.setattr(gm.requests, "post", post)
    yield Model
    gg.clear_safe_cache()


def _guardian(**settings):
    return gg.GuardianGovernance({"governance": {"guardian": settings}})


def test_input_is_judged_alone_against_the_rule(model):
    _guardian().pre_process({"query": "Hail damaged the roof."})
    [(url, body)] = model.sent
    assert url.endswith("/api/chat")
    assert body["messages"] == [{"role": "system", "content": gm.INPUT_RULE},
                                {"role": "user", "content": "Hail damaged the roof."}]
    assert body["think"] is False and body["options"]["temperature"] == 0


def test_thinking_can_be_turned_on_and_reads_env_strings(model):
    _guardian(thinking="true").pre_process({"query": "a"})
    _guardian(thinking="false").pre_process({"query": "b"})
    assert [body["think"] for _, body in model.sent] == [True, False]


@pytest.mark.parametrize("name", sorted(gm.OUTPUT_RULES))
def test_each_output_rule_blocks_and_is_named(model, name):
    model.flag = {gm.OUTPUT_RULES[name]: "<score> yes </score>"}
    with pytest.raises(PermissionError, match=rf"egress \({name}\)"):
        _guardian().post_process("the reply")


@pytest.mark.parametrize("answer", ["", "yes", "SAFE: fine", "<score> maybe </score>", "<score></score>"])
def test_an_answer_in_another_format_is_never_safe(model, answer):
    model.default = answer
    with pytest.raises(PermissionError, match="unavailable"):
        _guardian().pre_process({"query": "a claim"})
    assert len(gm.check_model("http://x", "new-guardian")) == len(gm.CASES)


def test_model_check_passes_only_when_every_case_is_right(monkeypatch):
    right = {text: flagged for _, text, flagged in gm.CASES}
    monkeypatch.setattr(gm, "judge", lambda base, model, rule, text, **_: (
        "UNSAFE" if right[text] else "SAFE", "", {}))
    assert gm.check_model("http://x", "m") == []
    monkeypatch.setattr(gm, "judge", lambda *a, **_: ("SAFE", "", {}))
    assert len(gm.check_model("http://x", "m")) == sum(right.values())
