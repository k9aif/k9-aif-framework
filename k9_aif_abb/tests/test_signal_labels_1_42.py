# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""Project, team and environment on every event (1.42.0).

Property: an application that declares ``project``, ``team`` and ``env`` in its own ``signals:`` block has
them on every event of every request, Router to Agent, so one store can group applications by project and
filter by environment; the framework defines the keys and ships no values (its config has them commented
out); a label that is not a short single-line string stops start-up, and nothing is attached.

Run: pytest k9_aif_abb/tests/test_signal_labels_1_42.py -v
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from k9_aif_abb.k9_core.agent.base_agent import BaseAgent
from k9_aif_abb.k9_core.orchestration.base_orchestrator import BaseOrchestrator
from k9_aif_abb.k9_core.router.k9_event_router import K9EventRouter
from k9_aif_abb.k9_factories.signal_sink_factory import SignalSinkFactory
from k9_aif_abb.k9_squad.base_squad import BaseSquad
from k9_aif_abb.k9_utils import trace_events
from k9_aif_abb.k9_utils.trace_events import emit_trace_event

LABELS = {"project": "document-intake", "team": "ap-operations", "env": "prod"}


class _Gov:
    def pre_process(self, payload, ctx=None):
        return payload

    def post_process(self, payload, ctx=None):
        return payload


class ReadAgent(BaseAgent):
    def execute(self, payload):
        emit_trace_event({"type": "LLMCall", "agent": "ReadAgent", "model": "m", "latency_ms": 3})
        return {"output": "ok"}


class Orch(BaseOrchestrator):
    layer = "IntakeOrchestrator"

    def __init__(self, config):
        super().__init__(config=config, governance=_Gov())
        self.squad = BaseSquad(squad_id="intake", agents=[ReadAgent(governance=_Gov())])
        self.squad.flow = [{"agent": "ReadAgent", "result_key": "r"}]

    def execute_flow(self, payload):
        return {"status": "completed", **self.execute_squads([self.squad], payload)}


def _config(tmp_path, **labels):
    return {"k9_env": "test",
            "signals": {"enabled": True, "app": "intake-app", "sink": "jsonl", **labels,
                        "jsonl": {"path": str(tmp_path / "{app}.jsonl")}},
            "router": {"messaging": False, "routes": {"doc.in": "IN"}}}


def _run(cfg):
    router = K9EventRouter(config=cfg)
    router.register_orchestrator("IN", Orch(cfg))
    router.route({"event_type": "doc.in", "job_id": "j-1"})
    SignalSinkFactory.sink().flush(2)


def _events(tmp_path):
    return [json.loads(line) for line in (tmp_path / "intake-app.jsonl").read_text().splitlines()]


def test_every_event_of_a_request_carries_the_applications_labels(tmp_path):
    _run(_config(tmp_path, **LABELS))
    events = _events(tmp_path)
    assert {e["type"] for e in events} >= {"Lifecycle", "LLMCall"}
    levels = {e.get("level") for e in events if e["type"] == "Lifecycle"}
    assert levels == {"router", "orchestrator", "squad", "agent"}
    for e in events:
        assert (e["app"], e["project"], e["team"], e["env"]) == ("intake-app", *LABELS.values()), e


def test_without_labels_events_have_none(tmp_path):
    _run(_config(tmp_path))
    assert all(not ({"project", "team", "env"} & set(e)) for e in _events(tmp_path))


def test_some_labels_only(tmp_path):
    _run(_config(tmp_path, env="dev"))
    assert all(e["env"] == "dev" and "project" not in e for e in _events(tmp_path))


@pytest.mark.parametrize("bad", [{"project": "a\nb"}, {"team": {"name": "x"}}, {"env": "x" * 121}, {"env": True}])
def test_a_bad_label_stops_start_up_and_attaches_nothing(tmp_path, bad):
    with pytest.raises(ValueError):
        SignalSinkFactory.configure(_config(tmp_path, **bad))
    assert SignalSinkFactory.sink() is None and trace_events.trace_labels() == {}


def test_only_the_defined_keys():
    with pytest.raises(ValueError):
        trace_events.set_trace_labels({"customer": "acme"})


def test_reset_clears_the_labels(tmp_path):
    SignalSinkFactory.configure(_config(tmp_path, **LABELS))
    assert trace_events.trace_labels() == LABELS
    SignalSinkFactory.reset()
    assert trace_events.trace_labels() == {}


def test_the_framework_config_ships_no_values():
    """ABB config defines the keys only; the values are the application's (SBB)."""
    path = Path(__file__).resolve().parents[1] / "config" / "config.yaml"
    block = yaml.safe_load(path.read_text())["signals"]
    assert not ({"app", "project", "team", "env"} & set(block))
    text = path.read_text()
    assert "# project:" in text and "# team:" in text and "# env:" in text


def test_otel_resource_names_project_environment_and_team():
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from k9_aif_abb.k9_signals.otel_signal_sink import OTelSignalSink

    sink = OTelSignalSink(dict(LABELS), app="intake-app", exporter=InMemorySpanExporter())
    attrs = dict(sink.provider.resource.attributes)
    sink.close()
    assert attrs["service.name"] == "intake-app" and attrs["service.namespace"] == "document-intake"
    assert attrs["deployment.environment.name"] == "prod" and attrs["k9.team"] == "ap-operations"
