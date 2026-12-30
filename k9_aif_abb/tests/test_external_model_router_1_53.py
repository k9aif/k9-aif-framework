# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""An application's own model router, and a router that asks a service (1.53.0).

Properties:
- ``inference.router`` takes any BaseModelRouter by ``class:`` + ``module:`` or a registered ``type``; a mistake
  raises at start-up, never a silent K9ModelRouter.
- A routing service only ever chooses among the models K9 allows; an answer outside them is never used.
- The service can't stop the application: down, slow, refusing or wrong, K9's rules decide.
- A confidential prompt is not sent unless the configuration says so.
- One request asks once, however many attempts it takes, unless the chosen model is what failed.

Run: pytest k9_aif_abb/tests/test_external_model_router_1_53.py -v
"""

import asyncio
import gc
import inspect
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import requests

from k9_aif_abb.k9_factories.llm_factory import LLMFactory
from k9_aif_abb.k9_factories.model_router_factory import ModelRouterFactory
from k9_aif_abb.k9_inference.models.inference_request import InferenceRequest
from k9_aif_abb.k9_inference.models.inference_response import InferenceResponse
from k9_aif_abb.k9_inference.models.route_decision import RouteDecision
from k9_aif_abb.k9_inference.routers import k9_model_router as kmr
from k9_aif_abb.k9_inference.routers.base_model_router import BaseModelRouter
from k9_aif_abb.k9_inference.routers.base_external_model_router import (
    BaseExternalModelRouter, ExternalPick, ExternalRouterRefusal)
from k9_aif_abb.k9_inference.routers.k9_model_router import K9ModelRouter, NoEligibleModelError
from k9_aif_abb.k9_utils.llm_invoke import llm_invoke, llm_route


# The exercise in SKILLS.md, Skill 3. test_the_exercise_is_this_class keeps the two the same.
class ServiceModelRouter(BaseExternalModelRouter):
    service_name = "my routing service"

    def select(self, request, candidates):
        reply = requests.post(f"{self.service['url']}/select", timeout=self.timeout_seconds, allow_redirects=False,
                              headers={"Authorization": f"Bearer {self.service.get('api_key', '')}"},
                              json={"prompt": request.prompt, "task_type": request.task_type, "models": candidates})
        if 400 <= reply.status_code < 500:
            raise ExternalRouterRefusal(f"HTTP {reply.status_code}")     # this request only; no cooldown
        if reply.status_code != 200:
            raise RuntimeError(f"HTTP {reply.status_code}")              # K9's rules decide, and it rests a while
        answer = reply.json()
        return ExternalPick(model=answer["model"], reason=answer.get("reason"), score=answer.get("score"),
                            session_id=answer.get("session_id"))


class OwnRouter(BaseModelRouter):
    def route(self, request):
        return RouteDecision(model_alias="general", rationale="own")

    def invoke(self, request):
        return InferenceResponse(output="own answer", model_alias="general")

    async def ainvoke(self, request):
        return self.invoke(request)


class NotARouter:
    pass


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    registry = dict(ModelRouterFactory._registry)
    ModelRouterFactory.reset()
    LLMFactory.reset()
    yield
    ModelRouterFactory._registry.clear()
    ModelRouterFactory._registry.update(registry)
    ModelRouterFactory.reset()
    LLMFactory.reset()


class Service:
    """A stand-in routing service: records what it was asked, answers what the test says."""

    def __init__(self):
        self.asked, self.headers, self.paths = [], [], []
        self.answer, self.status, self.delay = {"model": "coder", "reason": "code, hard", "score": 91.0,
                                                "scores": {"coder": 91.0, "general": 60.0},
                                                "session_id": "s-1"}, 200, 0.0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                outer.paths.append(self.path)
                outer.headers.append(dict(self.headers))
                outer.asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                time.sleep(outer.delay)
                body = json.dumps(outer.answer).encode()
                try:
                    self.send_response(outer.status)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def service():
    service = Service()
    yield service
    service.server.shutdown()
    service.server.server_close()


MODELS = {
    "general": {"provider": "ollama", "llm_ref": "general", "capabilities": ["chat"], "cost_tier": "minimal"},
    "coder": {"provider": "ollama", "llm_ref": "coder", "capabilities": ["code"], "cost_tier": "premium"},
    "cleared": {"provider": "ollama", "llm_ref": "cleared", "capabilities": ["chat", "confidential"]},
    "cleared2": {"provider": "ollama", "llm_ref": "cleared2", "capabilities": ["code", "confidential"]},
}


def _config(url, **service):
    return {"inference": {
        "router": {"type": "svc", "class": "ServiceModelRouter", "module": __name__, "persistence": {"enabled": False}, "service": {"url": url, **service}},
        "model_catalog": {"default_model": "general", "models": MODELS},
        "llm_factory": {"models": {a: {"model": f"{a}:30b"} for a in MODELS}},
        "retry": {"attempts": 3, "delay_seconds": 0, "unreachable_delay_seconds": 0}}}


class Llms:
    """Stands in for LLMFactory: which model was called, and which ones fail or answer nothing."""

    def __init__(self, monkeypatch):
        self.called, self.failing, self.empty_first = [], set(), 0
        monkeypatch.setattr(kmr.LLMFactory, "get", classmethod(lambda _cls, ref: self._llm(ref)))

    def _llm(self, ref):
        outer = self

        class Llm:
            def invoke(self, prompt, system_prompt=None):
                outer.called.append(ref)
                if ref in outer.failing:
                    raise RuntimeError("model down")
                if outer.empty_first > 0:
                    outer.empty_first -= 1
                    return ""
                return f"answer from {ref}"
        return Llm()


# --- the factory ------------------------------------------------------

def _own(**router):
    return {"inference": {"router": router, "llm_factory": {"models": {"general": {"model": "x"}}}}}


def test_own_router_by_class_and_module():
    router = ModelRouterFactory.get_router(_own(type="mine", **{"class": "OwnRouter", "module": __name__}))
    assert type(router).__name__ == "OwnRouter"


def test_own_router_by_registered_name():
    ModelRouterFactory.register("Mine", OwnRouter)
    ModelRouterFactory.register("mine", OwnRouter)                   # the same class again is a no-op
    assert isinstance(ModelRouterFactory.get_router(_own(type="mine")), OwnRouter)


def test_framework_names_are_not_taken_by_accident():
    with pytest.raises(ValueError, match="belongs to"):
        ModelRouterFactory.register("k9", OwnRouter)
    ModelRouterFactory.register("k9", OwnRouter, replace=True)
    assert isinstance(ModelRouterFactory.get_router(_own(type="k9")), OwnRouter)


@pytest.mark.parametrize("router, error", [
    ({"type": "nope"}, ValueError),
    ({"type": "mine", "class": "OwnRouter"}, ValueError),
    ({"type": "k9", "class": "OwnRouter", "module": __name__}, ValueError),
    ({"type": "mine", "class": "NotARouter", "module": __name__}, TypeError),
    ({"type": "mine", "class": "OwnRouter", "module": "no.such.module"}, ImportError),
])
def test_a_mistake_stops_the_start(router, error):
    with pytest.raises(error):
        ModelRouterFactory.get_router(_own(persistence={"enabled": False}, **router))


def test_framework_routers_unchanged():
    assert type(ModelRouterFactory.get_router(_own(persistence={"enabled": False}))) is K9ModelRouter
    ModelRouterFactory.reset()
    assert ModelRouterFactory.get_router(_own(type="default", default_model_alias="x")).default_model_alias == "x"


# --- asking the service -----------------------------------------------

def test_the_service_picks_and_k9_calls_the_model(service, monkeypatch):
    llms = Llms(monkeypatch)
    reply = llm_invoke(_config(service.url, api_key="k"), InferenceRequest(prompt="fix my pool", system_prompt="secret role"))
    assert (reply.output, llms.called) == ("answer from coder", ["coder"])
    assert service.paths == ["/select"] and service.headers[0]["Authorization"] == "Bearer k"
    asked = service.asked[0]
    assert asked["models"] == list(MODELS)
    assert "secret role" not in json.dumps(asked) and "llm_ref" not in json.dumps(asked)
    assert reply.route["router"] == "ServiceModelRouter" and reply.route["strategy"] == "external"
    assert reply.route["rationale"] == "my routing service: code, hard" and reply.route["router_session_id"] == "s-1"


def test_llm_route_gives_the_same_decision(service):
    assert llm_route(_config(service.url), InferenceRequest(prompt="p"))["route"]["strategy"] == "external"


def test_only_allowed_models_are_offered_and_nothing_else_is_accepted(service, monkeypatch):
    llms = Llms(monkeypatch)                                        # the service insists on "coder", not cleared
    reply = llm_invoke(_config(service.url, send_confidential=True), InferenceRequest(prompt="p", sensitivity="confidential"))
    assert service.asked[0]["models"] == ["cleared", "cleared2"]
    assert llms.called[0] in ("cleared", "cleared2")
    assert "not offered" in reply.route["rationale"]


def test_confidential_stays_home_by_default(service, monkeypatch):
    llms = Llms(monkeypatch)
    llm_invoke(_config(service.url), InferenceRequest(prompt="p", sensitivity="confidential"))
    assert service.asked == [] and llms.called[0].startswith("cleared")


def test_no_eligible_model_refuses_before_asking(service):
    with pytest.raises(NoEligibleModelError):
        ModelRouterFactory.get_router(_config(service.url)).route(
            InferenceRequest(prompt="p", required_capabilities=["nobody_has_this"]))
    assert service.asked == []


@pytest.mark.parametrize("answer, status", [({"model": "coder"}, 500), ({}, 200), (["x"], 200), ({"model": "coder"}, 302)])
def test_a_broken_service_never_stops_the_application(service, monkeypatch, answer, status):
    llms = Llms(monkeypatch)
    service.answer, service.status = answer, status
    reply = llm_invoke(_config(service.url), InferenceRequest(prompt="p", task_type="chat"))
    assert reply.output == "answer from general" and "gave no answer" in reply.route["rationale"]
    llm_invoke(_config(service.url), InferenceRequest(prompt="q", task_type="chat"))
    assert len(service.asked) == 1 and len(llms.called) == 2         # cooling down: not asked again


def test_a_refused_request_does_not_silence_the_others(service, monkeypatch):
    Llms(monkeypatch)
    service.status = 413
    assert "HTTP 413" in llm_invoke(_config(service.url), InferenceRequest(prompt="huge")).route["rationale"]
    service.status = 200
    assert llm_invoke(_config(service.url), InferenceRequest(prompt="p")).model_alias == "coder"


def test_unreachable_and_slow(service, monkeypatch):
    Llms(monkeypatch)
    service.delay = 1.0
    started = time.monotonic()
    reply = llm_invoke(_config(service.url, timeout_seconds=0.1), InferenceRequest(prompt="p", task_type="chat"))
    assert reply.model_alias == "general" and time.monotonic() - started < 0.8
    ModelRouterFactory.reset(), LLMFactory.reset()
    assert llm_invoke(_config("http://127.0.0.1:1"), InferenceRequest(prompt="p", task_type="chat")).model_alias == "general"


# --- attempts ---------------------------------------------------------

def test_an_empty_answer_is_retried_without_asking_again(service, monkeypatch):
    llms = Llms(monkeypatch)
    llms.empty_first = 1
    llm_invoke(_config(service.url), InferenceRequest(prompt="p"))
    assert llms.called == ["coder", "coder"] and len(service.asked) == 1


def test_a_failed_model_is_not_offered_again(service, monkeypatch):
    llms = Llms(monkeypatch)
    llms.failing = {"coder"}
    reply = llm_invoke(_config(service.url), InferenceRequest(prompt="p", task_type="code"))
    assert "coder" not in service.asked[1]["models"]
    assert llms.called[0] == "coder" and reply.model_alias != "coder"


def test_nothing_is_kept_about_a_finished_request(service, monkeypatch):
    Llms(monkeypatch)
    config = _config(service.url)
    for i in range(5):
        llm_invoke(config, InferenceRequest(prompt=f"p{i}"))
    gc.collect()
    assert len(ModelRouterFactory.get_router(config)._memory) == 0


def test_async_does_not_block_the_loop(service, monkeypatch):
    Llms(monkeypatch)
    service.delay = 0.4
    router = ModelRouterFactory.get_router(_config(service.url))

    async def run():
        ticks = 0
        task = asyncio.create_task(router.ainvoke(InferenceRequest(prompt="p")))
        while not task.done():
            await asyncio.sleep(0.02)
            ticks += 1
        chunks = [c async for c in router.ainvoke_stream(InferenceRequest(prompt="q"))]
        return ticks, task.result(), chunks

    ticks, reply, chunks = asyncio.run(run())
    assert ticks >= 8 and reply.model_alias == "coder" and chunks == ["answer from coder"]
    assert len(service.asked) == 2                                   # the stream's fallback did not ask twice


def test_the_exercise_is_this_class():
    root = Path(__file__).resolve().parents[2]
    if not (root / "SKILLS.md").exists():
        pytest.skip("SKILLS.md is not beside the package")
    assert inspect.getsource(ServiceModelRouter).strip() in (root / "SKILLS.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("stream", [False, True])
def test_ollama_is_held_to_a_configured_format(monkeypatch, stream):
    """``format`` in a model's settings reaches Ollama; without it the request is as before."""
    from k9_aif_abb.k9_core.inference import ollama_llm
    sent = []

    class Stop(Exception):
        pass

    class Session:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        def post(self, url, json=None):
            sent.append(json)
            raise Stop

    monkeypatch.setattr(ollama_llm.aiohttp, "ClientSession", Session)

    async def run(llm):
        if stream:
            [c async for c in llm.generate_stream("p")]
        else:
            await llm.generate("p")

    schema = {"type": "object"}
    LLMFactory.bootstrap({"inference": {"llm_factory": {"backend": "ollama", "models": {
        "held": {"model": "m", "format": schema}, "free": {"model": "m"}}}}})
    asyncio.run(run(LLMFactory.get("held")))
    asyncio.run(run(LLMFactory.get("free")))
    assert sent[0]["format"] == schema and "format" not in sent[1]
