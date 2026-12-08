# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework

"""
K9-AIF Integration Adapters — deterministic, non-agentic connectors to external
enterprise systems. These are ABB contracts; SBBs are registered via
IntegrationAdapterFactory.register().
"""

from .base_integration_adapter import BaseIntegrationAdapter
from .base_api_adapter import BaseApiAdapter
from .base_messaging_adapter import BaseMessagingAdapter
from .base_rules_adapter import BaseRulesAdapter
from .base_workflow_adapter import BaseWorkflowAdapter
from .base_process_flow_adapter import BaseProcessFlowAdapter
from .base_bpm_adapter import BaseBpmAdapter
from .base_data_adapter import BaseDataAdapter
from .integration_adapter_factory import IntegrationAdapterFactory
from .http_api_adapter import HttpApiAdapter
from .sql_data_adapter import SqlDataAdapter
from .k9_rules_adapter import K9RulesAdapter, RestRulesAdapter
from .gorules_adapter import GoRulesAdapter

# Built-in implementations (1.18); solutions register their own the same way.
IntegrationAdapterFactory.register("http", HttpApiAdapter)
IntegrationAdapterFactory.register("sql", SqlDataAdapter)
IntegrationAdapterFactory.register("k9_rules", K9RulesAdapter)
IntegrationAdapterFactory.register("rest_rules", RestRulesAdapter)
IntegrationAdapterFactory.register("gorules", GoRulesAdapter)

__all__ = [
    "BaseIntegrationAdapter",
    "BaseApiAdapter",
    "BaseMessagingAdapter",
    "BaseRulesAdapter",
    "BaseWorkflowAdapter",
    "BaseProcessFlowAdapter",
    "BaseBpmAdapter",
    "BaseDataAdapter",
    "IntegrationAdapterFactory",
    "HttpApiAdapter",
    "SqlDataAdapter",
    "GoRulesAdapter",
    "K9RulesAdapter",
    "RestRulesAdapter",
]
