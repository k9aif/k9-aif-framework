# SPDX-License-Identifier: Apache-2.0
"""config.yaml gives the EOC its own model router, through the framework's factory."""

import copy

from k9_aif_abb.k9_factories.llm_factory import LLMFactory
from k9_aif_abb.k9_factories.model_router_factory import ModelRouterFactory
from k9_aif_abb.k9_inference.models.inference_request import InferenceRequest
from k9_aif_abb.k9_utils.config_loader import load_yaml


def test_the_config_builds_the_eoc_router():
    config = copy.deepcopy(load_yaml("examples/K9X_Enterprise_Insurance_OperationsCenter/config/config.yaml"))
    config["inference"]["router"]["persistence"] = {"enabled": False}
    ModelRouterFactory.reset()
    LLMFactory.reset()
    try:
        router = ModelRouterFactory.get_router(config)
        assert type(router).__name__ == "EOCModelRouter"
        assert "Guardian required" in router.route(InferenceRequest(prompt="p", task_type="pii_detection")).rationale
    finally:
        ModelRouterFactory.reset()
        LLMFactory.reset()
