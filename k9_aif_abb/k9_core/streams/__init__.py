# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework

"""K9-AIF Enterprise Context Fabric ABB — stream contracts and event envelope."""

from k9_aif_abb.k9_core.streams.event_envelope import EventEnvelope
from k9_aif_abb.k9_core.streams.base_event_fabric import BaseEventFabric
from k9_aif_abb.k9_core.streams.base_context_stream import BaseContextStream
from k9_aif_abb.k9_core.streams.base_context_window import BaseContextWindow
from k9_aif_abb.k9_core.streams.base_context_projection import BaseContextProjection
from k9_aif_abb.k9_core.streams.base_envelope_mapper import BaseEnvelopeMapper
from k9_aif_abb.k9_core.streams.base_context_state import (
    BaseContextState,
    ContextUpdate,
    ContextValue,
)
from k9_aif_abb.k9_core.streams.event_governance_gate import (
    EventGovernanceGate,
    NoopGovernanceGate,
    GateDecision,
    GateResult,
)

__all__ = [
    "EventEnvelope",
    "BaseEventFabric",
    "BaseContextStream",
    "BaseContextWindow",
    "BaseContextProjection",
    "BaseContextState",
    "BaseEnvelopeMapper",
    "ContextUpdate",
    "ContextValue",
    "EventGovernanceGate",
    "NoopGovernanceGate",
    "GateDecision",
    "GateResult",
]
