# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework

"""
K9-AIF Factories Package

The `k9_factories` package provides factory components responsible for
constructing and provisioning runtime implementations of K9-AIF framework
services.

Factories enable configuration-driven instantiation of components such as
persistence backends, routers, orchestrators, governance modules,
connectors, and monitoring adapters.

They serve as the bridge between architectural abstractions (ABB layer) and
concrete runtime implementations, ensuring modularity, extensibility, and
decoupled design across the framework.


## Key Responsibilities

- Centralized creation of framework components
- Configuration-driven backend and provider selection
- Decoupling of implementation from usage
- Support for pluggable and extensible integrations
- Consistent construction patterns across framework layers


## Available Factory Modules

- connector_factory
- data_transformation_factory
- governance_factory
- llm_factory
- mcp_client_connection_factory
- message_factory
- model_router_factory
- monitor_factory
- object_storage_factory
- orchestration_factory
- persistence_factory
- retriever_factory
- router_factory
- security_factory
- streaming_factory


## Architectural Positioning

The `k9_factories` package is part of the framework’s construction layer.

It operationalizes architectural building blocks by instantiating concrete
components while preserving abstraction boundaries and enabling flexible,
configuration-driven system behavior.


## Usage Example

    from k9_aif_abb.k9_factories.persistence_factory import PersistenceFactory
    from k9_aif_abb.k9_factories.router_factory import RouterFactory

    # Example configuration
    config = {
        "persistence": {
            "backend": "sqlite"
        },
        "router": {
            "type": "default"
        }
    }

    # Create persistence backend
    store = PersistenceFactory.create(config)

    # Create router
    router = RouterFactory.create(config)

    # Use components
    route = router.route({"input": "sample payload"})


## Architectural Note

Factories are primarily consumed by SBB components (agents, orchestrators,
retrievers) rather than directly by end users. They enable runtime flexibility
while preserving strict separation between ABB contracts and SBB implementations.
"""

def reset_all() -> None:
    """Forget every configured object the factories hold for this process.

    The model factory, model router, message bus and orchestrator singletons keep one
    configuration per process (K9-AIF runs one application per process), and refuse a
    second, different one. Tests that use several configurations in one run call this
    between them. Registrations (name -> class) are kept.
    """
    from k9_aif_abb.k9_factories.llm_factory import LLMFactory
    from k9_aif_abb.k9_factories.message_factory import MessageFactory
    from k9_aif_abb.k9_factories.model_router_factory import ModelRouterFactory
    from k9_aif_abb.k9_factories.orchestration_factory import OrchestrationFactory

    ModelRouterFactory.reset()
    LLMFactory.reset()
    MessageFactory.reset()
    OrchestrationFactory.reset()

    from k9_aif_abb.k9_factories.credential_broker_factory import CredentialBrokerFactory
    CredentialBrokerFactory.reset()   # on_behalf_of (1.36.0)

    from k9_aif_abb.k9_factories.signal_sink_factory import SignalSinkFactory
    SignalSinkFactory.reset()         # K9X Signals sink (1.40.0): detached and closed

    from k9_aif_abb.k9_governance.guardian_governance import clear_safe_cache
    from k9_aif_abb.k9_governance.vision_governance import clear_vision_cache
    clear_vision_cache()        # pictures every stage cleared (1.46.0)
    clear_safe_cache()          # Guardian's process-wide cache of chunks judged SAFE (1.34.0)
