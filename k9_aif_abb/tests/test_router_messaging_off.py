# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""1.38.0: router.messaging off/on (BaseRouter.deliver, K9EventRouter.route).

Why: when the Router, Orchestrators, Squads and Agents all run in one process, Kafka between the Router and
its Orchestrators adds a broker and nothing else. With ``router.messaging: off`` the route (YAML, event_type ->
orchestrator) names the orchestrator and the Router calls it directly, returning its result. ``on`` (default)
keeps the message-bus behaviour unchanged. HIL is separate: a HIL orchestrator still needs its message bus.
"""

from __future__ import annotations

import pytest

from k9_aif_abb.k9_core.orchestration.base_hil_orchestrator import BaseHILOrchestrator
from k9_aif_abb.k9_core.router.k9_event_router import K9EventRouter


class _Orch:
    def __init__(self, name):
        self.name, self.calls = name, []

    def execute_flow(self, payload):
        self.calls.append(payload)
        return {"status": "completed", "by": self.name, "echo": payload.get("x")}


class _AsyncOrch(_Orch):
    async def execute_flow(self, payload):
        self.calls.append(payload)
        return {"status": "completed", "by": self.name}


class _Bus:
    def __init__(self):
        self.sent = []

    def publish_to(self, topic, payload):
        self.sent.append((topic, payload))


def _router(router_block, bus=None, tmp_path=None):
    cfg = {"k9_env": "test", "router": router_block,
           "hil": {"db_path": str(tmp_path / "hil.db")} if tmp_path else {}}
    return K9EventRouter(config=cfg, message_bus=bus)


def test_messaging_off_calls_the_routed_orchestrator_and_returns_its_result(tmp_path):
    r = _router({"messaging": False, "routes": {"docs.intake": "Intake", "docs.search": "Search"}}, tmp_path=tmp_path)
    intake, search = _Orch("Intake"), _Orch("Search")
    r.register_orchestrator("Intake", intake)
    r.register_orchestrator("Search", search)
    r.check_routes()
    out = r.route({"event_type": "docs.search", "x": 7})
    assert out == {"status": "completed", "by": "Search", "echo": 7}
    assert len(search.calls) == 1 and not intake.calls


def test_yaml_off_string_and_default_route(tmp_path):
    r = _router({"messaging": "off", "routes": {"a": "A"}, "default": "D"}, tmp_path=tmp_path)
    a, d = _Orch("A"), _Orch("D")
    r.register_orchestrator("A", a)
    r.register_orchestrator("D", d)
    assert r.route({"event_type": "unknown"})["by"] == "D"


def test_no_route_and_no_default_raises_never_drops(tmp_path):
    r = _router({"messaging": False, "routes": {"a": "A"}}, tmp_path=tmp_path)
    r.register_orchestrator("A", _Orch("A"))
    with pytest.raises(LookupError):
        r.route({"event_type": "b"})


def test_unregistered_orchestrator_fails_at_startup_check(tmp_path):
    r = _router({"messaging": False, "routes": {"a": "Missing"}}, tmp_path=tmp_path)
    with pytest.raises(LookupError):
        r.check_routes()


def test_async_orchestrator_is_awaited(tmp_path):
    r = _router({"messaging": False, "routes": {"a": "A"}}, tmp_path=tmp_path)
    r.register_orchestrator("A", _AsyncOrch("A"))
    assert r.route({"event_type": "a"}) == {"status": "completed", "by": "A"}


def test_routes_read_from_router_yaml(tmp_path):
    f = tmp_path / "router.yaml"
    f.write_text("router:\n  messaging: off\n  routes:\n    docs.intake: Intake\n", encoding="utf-8")
    r = _router({"file": str(f)}, tmp_path=tmp_path)
    r.register_orchestrator("Intake", _Orch("Intake"))
    assert r.route({"event_type": "docs.intake"})["by"] == "Intake"


def test_missing_router_yaml_raises(tmp_path):
    # 1.39.0: at construction (check_messaging reads the router settings), not on the first event
    with pytest.raises(FileNotFoundError):
        _router({"file": str(tmp_path / "nope.yaml")}, tmp_path=tmp_path)


def test_hil_orchestrator_without_bus_refused_with_messaging_off(tmp_path):
    hil = BaseHILOrchestrator.__new__(BaseHILOrchestrator)   # no __init__: only the type and its bus matter here
    hil.message_bus = None
    r = _router({"messaging": False, "routes": {"review": "Review"}}, tmp_path=tmp_path)
    r.register_orchestrator("Review", hil)
    with pytest.raises(RuntimeError, match="HIL"):
        r.check_routes()
    hil.message_bus = _Bus()                                  # with its own bus, HIL requests can still go out
    r.check_routes()


def test_messaging_on_is_unchanged_table_publishes(tmp_path):
    bus = _Bus()
    cfg = {"k9_env": "test", "routing": {"table": {"claims_submitted": "claims.in"}},
           "hil": {"db_path": str(tmp_path / "hil.db")}}
    r = K9EventRouter(config=cfg, message_bus=bus)
    out = r.route({"event_type": "claims_submitted"})
    assert out["routed"] and out["topic"] == "claims.in" and bus.sent[0][0] == "claims.in"


def test_deliver_with_messaging_on_publishes_to_route_topic(tmp_path):
    bus = _Bus()
    r = _router({"messaging": True, "routes": {"docs.search": {"orchestrator": "Search", "topic": "docs.search.in"}}},
                bus=bus, tmp_path=tmp_path)
    out = r.deliver({"event_type": "docs.search"})
    assert out["topic"] == "docs.search.in" and bus.sent[0][0] == "docs.search.in"
