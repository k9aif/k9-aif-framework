# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""1.45.0: with router persistence off, any thread of the process can make a model call."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from k9_aif_abb.k9_factories.llm_factory import LLMFactory
from k9_aif_abb.k9_factories.model_router_factory import ModelRouterFactory
from k9_aif_abb.k9_inference.models.inference_request import InferenceRequest
from k9_aif_abb.k9_utils.llm_invoke import llm_invoke


@pytest.fixture
def clean():
    ModelRouterFactory.reset()
    LLMFactory.reset()
    yield
    ModelRouterFactory.reset()
    LLMFactory.reset()


@pytest.mark.parametrize("persistence", [{"enabled": False}, {"provider": "memory"}])
def test_parallel_model_calls_share_the_in_memory_store(clean, persistence):
    config = {"inference": {
        "llm_factory": {"backend": "mock", "provider": "mock", "models": {"general": {"model": "m"}}},
        "model_catalog": {"default_model": "general",
                          "models": {"general": {"provider": "mock", "llm_ref": "general", "capabilities": ["general"]}}},
        "router": {"type": "k9_model_router", "default_model": "general", "persistence": persistence}}}
    together = Barrier(6)

    def call(i):
        together.wait(10)
        return llm_invoke(config, InferenceRequest(prompt=f"hello {i}", task_type="general"), max_retries=1).output

    with ThreadPoolExecutor(6) as pool:
        assert all(pool.map(call, range(6)))
