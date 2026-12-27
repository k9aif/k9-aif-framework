# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""What a model call records (1.41.0): token counts, how the model was chosen, cost.

Property: every LLMCall event carries the token counts the model server reported (never
estimated), how the router chose the model (router, strategy, score, rationale, the
capabilities the request required and the models that had them), how many attempts the call
took, and a cost only when the solution's catalog states a price and the counts it needs are
known. None of it is content: the event recorded at ``capture: metadata`` has no prompt text.

Before 1.41.0 every backend returned plain text, so the counts were dropped and tokens_in /
tokens_out were null for every application, and the routing decision never left the router.

Run: pytest k9_aif_abb/tests/test_llm_call_details_1_41.py -v
"""

import asyncio
from contextlib import nullcontext
import pickle
from types import SimpleNamespace

import pytest

from k9_aif_abb.k9_core.inference import ollama_llm, watsonx_llm
from k9_aif_abb.k9_core.inference.base_llm import BaseLLM
from k9_aif_abb.k9_core.inference.llm_text import LLMText, finish_reason_of, usage_of
from k9_aif_abb.k9_core.inference.mock_llm import MockLLM
from k9_aif_abb.k9_core.inference.ollama_llm import OllamaLLM
from k9_aif_abb.k9_core.inference.openai_llm import OpenAILLM
from k9_aif_abb.k9_core.inference.watsonx_llm import WatsonxLLM
from k9_aif_abb.k9_core.signals.base_signal_sink import BaseSignalSink
from k9_aif_abb.k9_factories.model_router_factory import ModelRouterFactory
from k9_aif_abb.k9_inference.catalog.model_catalog import ModelCatalog
from k9_aif_abb.k9_inference.models.inference_request import InferenceRequest
from k9_aif_abb.k9_inference.routers import k9_model_router as kmr
from k9_aif_abb.k9_inference.routers.k9_model_router import K9ModelRouter
from k9_aif_abb.k9_storage.routing_state_store import RoutingStateStore
from k9_aif_abb.k9_storage.sqlite_database_storage import SQLiteDatabaseStorage
from k9_aif_abb.k9_utils import trace_events
from k9_aif_abb.k9_utils.llm_invoke import call_cost, llm_invoke

SECRET = "Quarterly figures for Acme: revenue 4.2M"

MODELS = {
    "general": {"provider": "ollama", "llm_ref": "general", "capabilities": ["chat"]},
    "extract": {"provider": "openai", "llm_ref": "extract", "capabilities": ["extraction", "confidential"],
                "pricing": {"input_per_million": 2.5, "output_per_million": 10, "currency": "USD"}},
}


def _router(models=None):
    return K9ModelRouter(catalog=ModelCatalog({"default_model": "general", "models": models or MODELS}),
                         config={"inference": {"router": {"learning": {"refresh_seconds": 0}}}},
                         state_store=RoutingStateStore(SQLiteDatabaseStorage(db_path=":memory:")))


def _config(models=None):
    return {"inference": {"model_catalog": {"default_model": "general", "models": models or MODELS},
                          "llm_factory": {"models": {"general": {"model": "granite4:8b"},
                                                     "extract": {"model": "gpt-test"}}}}}


class Reporting(BaseLLM):
    """A backend whose server reports counts."""

    def __init__(self, tokens_in=120, tokens_out=30, finish="stop"):
        super().__init__(name="Reporting")
        self.counts = (tokens_in, tokens_out, finish)

    async def generate(self, prompt, system_prompt=None):
        t_in, t_out, finish = self.counts
        return LLMText("the answer", tokens_in=t_in, tokens_out=t_out, finish_reason=finish)


class Silent(BaseLLM):
    """A backend that is not told the counts: plain str, as before 1.41.0."""

    async def generate(self, prompt, system_prompt=None):
        return "the answer"


@pytest.fixture
def events():
    seen = []
    trace_events.add_trace_sink(seen.append, "test_1_41")
    yield seen
    trace_events.remove_trace_sink("test_1_41")


def _run(monkeypatch, llm, request, models=None):
    router = _router(models)
    monkeypatch.setattr(kmr.LLMFactory, "get", staticmethod(lambda ref: llm))
    monkeypatch.setattr(ModelRouterFactory, "get_router", staticmethod(lambda config: router))
    return llm_invoke(_config(models), request, max_retries=1)


def _llm_calls(events):
    return [e for e in events if e.get("type") == "LLMCall"]


# ---------------------------------------------------------------------------
# LLMText: still a str
# ---------------------------------------------------------------------------

def test_llmtext_is_a_str_with_counts():
    t = LLMText("hello", tokens_in=10, tokens_out=2, finish_reason="stop")
    assert t == "hello" and isinstance(t, str) and t.upper() == "HELLO"
    assert usage_of(t) == {"input": 10, "output": 2, "total": 12}
    assert finish_reason_of(t) == "stop"
    assert usage_of(pickle.loads(pickle.dumps(t))) == {"input": 10, "output": 2, "total": 12}


def test_plain_text_and_unreported_counts_are_unknown_not_zero():
    assert usage_of("hello") is None
    assert usage_of(LLMText("hello")) is None
    assert usage_of(LLMText("hello", tokens_in="n/a", tokens_out=-1)) is None
    assert usage_of(LLMText("hello", tokens_in=7)) == {"input": 7}      # no total from one count


# ---------------------------------------------------------------------------
# Each backend passes on what its server reported
# ---------------------------------------------------------------------------

class _Resp:
    def __init__(self, data):
        self.status, self._data = 200, data

    async def text(self):
        import json
        return json.dumps(self._data)

    async def json(self):
        return self._data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _Session:
    def __init__(self, data):
        self._data = data

    def post(self, *a, **k):
        return _Resp(self._data)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def test_ollama_reports_prompt_and_eval_counts(monkeypatch):
    llm = OllamaLLM(host="http://ollama.test", model="granite4:8b")
    monkeypatch.setattr(llm, "_verify_model", lambda: asyncio.sleep(0))
    reply = {"response": "the answer", "prompt_eval_count": 812, "eval_count": 64, "done_reason": "stop"}
    monkeypatch.setattr(ollama_llm.aiohttp, "ClientSession", lambda **k: _Session(reply))
    out = asyncio.run(llm.generate("summarise"))
    assert out == "the answer"
    assert usage_of(out) == {"input": 812, "output": 64, "total": 876} and finish_reason_of(out) == "stop"


def test_ollama_cached_prompt_reports_output_only(monkeypatch):
    llm = OllamaLLM(host="http://ollama.test", model="granite4:8b")
    monkeypatch.setattr(llm, "_verify_model", lambda: asyncio.sleep(0))
    monkeypatch.setattr(ollama_llm.aiohttp, "ClientSession",
                        lambda **k: _Session({"response": "ok", "eval_count": 3}))
    assert usage_of(asyncio.run(llm.generate("again"))) == {"output": 3}


def test_openai_reports_usage():
    llm = OpenAILLM(api_key="test", model="gpt-test", base_url="http://openai.test/v1")

    class Completions:
        async def create(self, **kwargs):
            choice = SimpleNamespace(message=SimpleNamespace(content="the answer"), finish_reason="length")
            return SimpleNamespace(choices=[choice], usage=SimpleNamespace(prompt_tokens=50, completion_tokens=9))

    llm._new_client = lambda: nullcontext(SimpleNamespace(chat=SimpleNamespace(completions=Completions())))
    out = asyncio.run(llm.generate("extract"))
    assert usage_of(out) == {"input": 50, "output": 9, "total": 59} and finish_reason_of(out) == "length"


def test_watsonx_reports_token_counts(monkeypatch):
    llm = WatsonxLLM(api_key="k", project_id="p", base_url="http://wx.test")
    monkeypatch.setattr(llm, "_get_token", lambda session: asyncio.sleep(0, result="tok"))
    reply = {"results": [{"generated_text": "the answer", "input_token_count": 40,
                          "generated_token_count": 12, "stop_reason": "eos_token"}]}
    monkeypatch.setattr(watsonx_llm.aiohttp, "ClientSession", lambda **k: _Session(reply))
    out = asyncio.run(llm.generate("summarise"))
    assert usage_of(out) == {"input": 40, "output": 12, "total": 52} and finish_reason_of(out) == "eos_token"


def test_mock_reports_its_own_counts():
    out = asyncio.run(MockLLM().generate("two words"))
    assert usage_of(out)["input"] == 2 and usage_of(out)["output"] > 0


# ---------------------------------------------------------------------------
# The router and llm_invoke: the LLMCall event
# ---------------------------------------------------------------------------

def test_llm_call_carries_tokens_and_the_routing_decision(monkeypatch, events):
    resp = _run(monkeypatch, Reporting(), InferenceRequest(prompt=SECRET, task_type="chat",
                                                           metadata={"agent": "SummaryAgent"}))
    assert resp.token_usage == {"input": 120, "output": 30, "total": 150}
    [e] = _llm_calls(events)
    assert (e["tokens_in"], e["tokens_out"], e["finish_reason"]) == (120, 30, "stop")
    assert e["model"] == "granite4:8b" and e["model_alias"] == "general"
    assert e["router"] == "K9ModelRouter" and e["route_strategy"] == "rules"
    assert e["route_score"] == 3.0 and "score=3.0" in e["route_rationale"]
    assert e["route_eligible"] == ["general", "extract"]
    assert e["route_rule_scores"] == {"general": 3.0, "extract": 0.0}
    assert e["attempts"] == 1 and e["total_ms"] >= 0
    assert "cost" not in e            # a local model has no price, so no cost, not a made-up one


def test_confidential_request_records_what_it_required_and_its_cost(monkeypatch, events):
    _run(monkeypatch, Reporting(tokens_in=1000, tokens_out=200),
         InferenceRequest(prompt=SECRET, task_type="extraction", sensitivity="confidential"))
    [e] = _llm_calls(events)
    assert e["model_alias"] == "extract" and e["sensitivity"] == "confidential"
    assert e["route_required_capabilities"] == ["confidential"] and e["route_eligible"] == ["extract"]
    assert e["cost"] == pytest.approx((2.5 * 1000 + 10 * 200) / 1_000_000) and e["currency"] == "USD"


def test_default_fallback_is_named_in_the_rationale(monkeypatch, events):
    _run(monkeypatch, Reporting(), InferenceRequest(prompt="hi", task_type="nothing_matches"))
    [e] = _llm_calls(events)
    assert e["model_alias"] == "general" and e["route_strategy"] == "default"
    assert "no rule matched: default model" in e["route_rationale"]


def test_backend_without_counts_leaves_them_null_and_no_cost(monkeypatch, events):
    resp = _run(monkeypatch, Silent(), InferenceRequest(prompt="x", task_type="extraction",
                                                        sensitivity="confidential"))
    assert resp.token_usage is None
    [e] = _llm_calls(events)
    assert e["tokens_in"] is None and e["tokens_out"] is None and "cost" not in e


def test_retries_are_counted(monkeypatch, events):
    class FlakyOnce(Reporting):
        calls = 0

        async def generate(self, prompt, system_prompt=None):
            FlakyOnce.calls += 1
            return "" if FlakyOnce.calls == 1 else await super().generate(prompt)

    router = _router()
    monkeypatch.setattr(kmr.LLMFactory, "get", staticmethod(lambda ref: FlakyOnce()))
    monkeypatch.setattr(ModelRouterFactory, "get_router", staticmethod(lambda config: router))
    llm_invoke(_config(), InferenceRequest(prompt="x", task_type="chat"), max_retries=2, retry_delay_s=0)
    [e] = _llm_calls(events)
    assert e["attempts"] == 2


def test_async_path_fills_the_same_fields():
    router = _router()
    kmr_get = kmr.LLMFactory.get
    try:
        kmr.LLMFactory.get = staticmethod(lambda ref: Reporting())
        resp = asyncio.run(router.ainvoke(InferenceRequest(prompt="x", task_type="chat")))
    finally:
        kmr.LLMFactory.get = kmr_get
    assert resp.token_usage == {"input": 120, "output": 30, "total": 150}
    assert resp.finish_reason == "stop" and resp.route["router"] == "K9ModelRouter"


# ---------------------------------------------------------------------------
# Cost
# ---------------------------------------------------------------------------

def test_cost_needs_a_price_and_the_counts_it_uses():
    assert call_cost({}, 10, 10) == {}
    assert call_cost({"pricing": {"input_per_million": 1}}, None, 5) == {}
    assert call_cost({"pricing": {"input_per_million": 1}}, 1_000_000, None) == {"cost": 1.0, "currency": "USD"}
    assert call_cost({"pricing": {"output_per_million": 3, "currency": "EUR"}}, None, 500_000) == \
        {"cost": 1.5, "currency": "EUR"}


def test_bad_pricing_is_refused():
    with pytest.raises(ValueError):
        call_cost({"pricing": {"input_per_million": "cheap"}}, 1, 1)
    with pytest.raises(ValueError):
        call_cost({"pricing": 3}, 1, 1)


# ---------------------------------------------------------------------------
# Nothing here is content
# ---------------------------------------------------------------------------

def test_recorded_event_has_the_details_and_no_content(monkeypatch, events):
    _run(monkeypatch, Reporting(), InferenceRequest(prompt=SECRET, system_prompt="You summarise.",
                                                    task_type="chat"))
    [e] = _llm_calls(events)
    class Keep(BaseSignalSink):
        def write(self, event):
            pass

    kept = Keep({"capture": "metadata"}, app="t").prepare(e)
    flat = repr(kept)
    assert "Acme" not in flat and "summarise" not in flat
    assert kept["tokens_in"] == 120 and kept["route_eligible"] == ["general", "extract"]


def test_guardian_reports_its_counts(monkeypatch, events):
    from k9_aif_abb.k9_governance import guardian_governance as gg
    from k9_aif_abb.k9_governance import guardian_model

    class R:
        ok, status_code = True, 200

        def json(self):
            return {"message": {"content": "<score> no </score>"}, "prompt_eval_count": 300, "eval_count": 5}

    monkeypatch.setattr(guardian_model.requests, "post", lambda *a, **k: R())
    g = gg.GuardianGovernance({"governance": {"guardian": {"enabled": True, "cache_size": 0}}})
    g._call_guardian("Is it risky?", "some text", phase="pre", agent="ParseAgent")
    [e] = _llm_calls(events)
    assert (e["tokens_in"], e["tokens_out"], e["verdict"]) == (300, 5, "SAFE")
    assert e["router"] == "GuardianGovernance"
