# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""Page images on InferenceRequest and the Docling VLM pipeline (1.37.0).

Property: a request that carries images reaches only a model the catalog marks
``vision``, served by a backend that accepts images; otherwise the call fails.
Images are never dropped silently. Before 1.37.0 a request had no place for an
image, so a vision model could only be given text.

Run: pytest k9_aif_abb/tests/test_vision_inputs_1_37.py -v
"""

import asyncio
from contextlib import nullcontext
import json

import httpx
import pytest
from pydantic import ValidationError

from k9_aif_abb.k9_agents.retrieval.docling_parser import DoclingParser
from k9_aif_abb.k9_core.inference.base_llm import BaseLLM
from k9_aif_abb.k9_core.inference.mock_llm import MockLLM
from k9_aif_abb.k9_core.inference.ollama_llm import OllamaLLM
from k9_aif_abb.k9_core.inference.openai_llm import OpenAILLM
from k9_aif_abb.k9_inference.catalog.model_catalog import ModelCatalog
from k9_aif_abb.k9_inference.models.inference_request import InferenceRequest
from k9_aif_abb.k9_inference.routers import k9_model_router as kmr
from k9_aif_abb.k9_inference.routers.k9_model_router import (
    ImageInputUnsupportedError, K9ModelRouter, NoEligibleModelError)
from k9_aif_abb.k9_storage.routing_state_store import RoutingStateStore
from k9_aif_abb.k9_storage.sqlite_database_storage import SQLiteDatabaseStorage

PNG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="

MODELS = {
    "text": {"provider": "ollama", "llm_ref": "text", "capabilities": ["chat", "extraction"]},
    "vision": {"provider": "openai", "llm_ref": "vision", "capabilities": ["extraction", "vision"]},
}


def _router(models=None):
    return K9ModelRouter(catalog=ModelCatalog({"default_model": "text", "models": models or MODELS}),
                         config={"inference": {"router": {"learning": {"refresh_seconds": 0}}}},
                         state_store=RoutingStateStore(SQLiteDatabaseStorage(db_path=":memory:")))


class TextOnly(BaseLLM):
    async def generate(self, prompt, system_prompt=None):
        return "text answer"


# ---------------------------------------------------------------------------
# The request
# ---------------------------------------------------------------------------

def test_request_takes_data_urls_and_links():
    req = InferenceRequest(prompt="read it", images=[PNG, "https://example.test/page1.png"])
    assert len(req.images) == 2


@pytest.mark.parametrize("bad", ["iVBORw0KGgo=", "file:///etc/passwd", "data:text/plain;base64,aGk=", ""])
def test_request_refuses_anything_else(bad):
    with pytest.raises(ValidationError):
        InferenceRequest(prompt="read it", images=[bad])


def test_request_without_images_is_unchanged():
    assert InferenceRequest(prompt="hi").images is None
    assert InferenceRequest(prompt="hi", images=[]).images is None


# ---------------------------------------------------------------------------
# Routing: images need a vision model
# ---------------------------------------------------------------------------

def test_images_route_only_to_a_vision_model():
    req = InferenceRequest(prompt="extract the invoice", task_type="extraction", images=[PNG])
    assert _router().route(req).model_alias == "vision"


def test_no_vision_model_fails_closed():
    req = InferenceRequest(prompt="extract the invoice", images=[PNG])
    with pytest.raises(NoEligibleModelError):
        _router(models={"text": MODELS["text"]}).route(req)


def test_text_request_still_routes_as_before():
    assert _router().route(InferenceRequest(prompt="hello", task_type="chat")).model_alias == "text"


def test_router_passes_images_to_the_backend(monkeypatch):
    llm = MockLLM()
    monkeypatch.setattr(kmr.LLMFactory, "get", staticmethod(lambda ref: llm))
    resp = _router().invoke(InferenceRequest(prompt="extract", images=[PNG]))
    assert resp.model_alias == "vision"
    assert llm.last_images == [PNG]
    assert "images=1" in resp.output


def test_router_passes_images_async(monkeypatch):
    llm = MockLLM()
    monkeypatch.setattr(kmr.LLMFactory, "get", staticmethod(lambda ref: llm))
    asyncio.run(_router().ainvoke(InferenceRequest(prompt="extract", images=[PNG])))
    assert llm.last_images == [PNG]


def test_backend_without_image_support_is_refused_not_dropped(monkeypatch):
    monkeypatch.setattr(kmr.LLMFactory, "get", staticmethod(lambda ref: TextOnly()))
    with pytest.raises(ImageInputUnsupportedError):
        _router().invoke(InferenceRequest(prompt="extract", images=[PNG]))


def test_refusal_is_not_retried_by_llm_invoke(monkeypatch):
    from k9_aif_abb.k9_factories.model_router_factory import ModelRouterFactory
    from k9_aif_abb.k9_utils.llm_invoke import llm_invoke
    calls = []

    class Counting(TextOnly):
        async def generate(self, prompt, system_prompt=None):
            calls.append(prompt)
            return "x"

    router = _router()
    monkeypatch.setattr(kmr.LLMFactory, "get", staticmethod(lambda ref: Counting()))
    monkeypatch.setattr(ModelRouterFactory, "get_router", staticmethod(lambda config: router))
    with pytest.raises(ImageInputUnsupportedError):
        llm_invoke({}, InferenceRequest(prompt="extract", images=[PNG]), max_retries=3, retry_delay_s=0)
    assert calls == []          # the prompt was never sent without its image


def test_text_request_never_gets_an_images_argument(monkeypatch):
    monkeypatch.setattr(kmr.LLMFactory, "get", staticmethod(lambda ref: TextOnly()))
    assert _router().invoke(InferenceRequest(prompt="hello", task_type="chat")).output == "text answer"


# ---------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------

def test_openai_backend_sends_image_parts():
    llm = OpenAILLM(api_key="test", model="ibm-granite/granite-vision-5.0-4b", base_url="http://vllm.test/v1")
    sent = {}

    class Completions:
        async def create(self, **kwargs):
            sent.update(kwargs)
            msg = type("M", (), {"content": '{"amount": 12}'})
            return type("R", (), {"choices": [type("C", (), {"message": msg})]})

    client = type("Client", (), {"chat": type("Chat", (), {"completions": Completions()})})
    llm._new_client = lambda: nullcontext(client)
    out = asyncio.run(llm.generate("extract", system_prompt="You extract invoices.", images=[PNG]))
    assert out == '{"amount": 12}'
    user = sent["messages"][-1]
    assert user["role"] == "user"
    assert user["content"][0] == {"type": "image_url", "image_url": {"url": PNG}}
    assert user["content"][-1] == {"type": "text", "text": "extract"}


def test_ollama_backend_sends_bare_base64(monkeypatch):
    llm = OllamaLLM(host="http://ollama.test", model="granite3.2-vision")
    assert llm._ollama_images([PNG]) == [PNG.split(",", 1)[1]]
    with pytest.raises(ValueError):
        llm._ollama_images(["https://example.test/page.png"])


def test_only_backends_that_take_images_say_so():
    assert OpenAILLM.supports_images and OllamaLLM.supports_images and MockLLM.supports_images
    assert BaseLLM.supports_images is False


# ---------------------------------------------------------------------------
# DoclingParser: the VLM pipeline
# ---------------------------------------------------------------------------

def _docling(seen):
    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.read().decode("latin-1")
        return httpx.Response(200, json={"status": "success", "document": {"md_content": "# Invoice"}, "errors": []})
    return httpx.MockTransport(handler)


def test_standard_pipeline_sends_the_same_request_as_before(tmp_path):
    seen = {}
    f = tmp_path / "inv.pdf"
    f.write_bytes(b"%PDF-1.4 fake")
    DoclingParser(transport=_docling(seen)).execute({"path": str(f)})
    assert 'name="pipeline"' not in seen["body"]


def test_vlm_pipeline_and_options_reach_docling_serve(tmp_path):
    seen = {}
    f = tmp_path / "inv.pdf"
    f.write_bytes(b"%PDF-1.4 fake")
    cfg = {"retrieval": {"docling": {"pipeline": "vlm", "options": {"vlm_pipeline_preset": "granite_docling"}}}}
    out = DoclingParser(config=cfg, transport=_docling(seen)).execute({"path": str(f)})
    assert out["markdown"] == "# Invoice"
    assert 'name="pipeline"\r\n\r\nvlm' in seen["body"]
    assert 'name="vlm_pipeline_preset"\r\n\r\ngranite_docling' in seen["body"]


def test_argument_wins_over_config():
    cfg = {"retrieval": {"docling": {"pipeline": "vlm"}}}
    assert DoclingParser(config=cfg, pipeline="standard").pipeline == "standard"


def test_unknown_pipeline_or_reserved_option_fails_at_construction():
    with pytest.raises(ValueError):
        DoclingParser(pipeline="magic")
    with pytest.raises(ValueError):
        DoclingParser(options={"do_ocr": False})
