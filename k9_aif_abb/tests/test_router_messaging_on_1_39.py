# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""1.39.0: router.messaging on, topics and start-up checks (BaseRouter.topic_for / check_messaging).

Property: with messaging on, an event is published to the topic its route names in router.yaml, else the one in
routing.table; and a Router whose declared routes cannot all be published, because a route has no topic in
either place or the Router has no message bus, refuses to start instead of failing on the first event.
"""

from __future__ import annotations

import pytest

from k9_aif_abb.k9_core.router.k9_event_router import K9EventRouter


class _Bus:
    def __init__(self):
        self.sent = []

    def publish_to(self, topic, payload):
        self.sent.append((topic, payload))


class _Orch:
    def __init__(self):
        self.calls = []

    def execute_flow(self, payload):
        self.calls.append(payload)
        return {"status": "completed"}


def _router(router_block=None, table=None, bus=None, tmp_path=None):
    cfg = {"k9_env": "test", "hil": {"db_path": str(tmp_path / "hil.db")} if tmp_path else {}}
    if router_block is not None:
        cfg["router"] = router_block
    if table is not None:
        cfg["routing"] = {"table": table}
    return K9EventRouter(config=cfg, message_bus=bus)


def test_router_yaml_topic_wins_over_routing_table(tmp_path):
    bus = _Bus()
    r = _router({"messaging": "on", "routes": {"docs.find": {"orchestrator": "Find", "topic": "find.v2"}}},
                table={"docs.find": "find.v1"}, bus=bus, tmp_path=tmp_path)
    out = r.route({"event_type": "docs.find"})
    assert out["topic"] == "find.v2" and bus.sent[0][0] == "find.v2"


def test_routing_table_is_the_fallback_for_a_route_without_a_topic(tmp_path):
    bus = _Bus()
    r = _router({"messaging": True, "routes": {"docs.find": "Find"}}, table={"docs.find": "find.in"},
                bus=bus, tmp_path=tmp_path)
    assert r.route({"event_type": "docs.find"})["topic"] == "find.in"


def test_default_topic_then_intent_topic(tmp_path):
    bus = _Bus()
    r = _router({"messaging": True, "default": {"orchestrator": "Any", "topic": "any.in"}}, bus=bus,
                tmp_path=tmp_path)
    assert r.route({"event_type": "something.else"})["topic"] == "any.in"
    plain = _router(None, table={"a": "a.in"}, bus=_Bus(), tmp_path=tmp_path)           # pre-1.38 form, unchanged
    assert plain.route({"event_type": "unknown"})["topic"] == "intent.in"


def test_a_declared_route_with_no_topic_refuses_to_start(tmp_path):
    with pytest.raises(LookupError, match="docs.find"):
        _router({"messaging": "on", "routes": {"docs.find": "Find", "docs.ok": {"orchestrator": "Ok", "topic": "ok"}}},
                bus=_Bus(), tmp_path=tmp_path)


def test_a_default_with_no_topic_refuses_to_start(tmp_path):
    with pytest.raises(LookupError, match="router.default"):
        _router({"messaging": "on", "default": "Any"}, bus=_Bus(), tmp_path=tmp_path)


def test_declared_routes_without_a_bus_refuse_to_start(tmp_path):
    with pytest.raises(RuntimeError, match="no message_bus"):
        _router({"messaging": "on", "routes": {"docs.find": {"orchestrator": "Find", "topic": "find.in"}}},
                tmp_path=tmp_path)


def test_messaging_off_needs_no_topics(tmp_path):
    r = _router({"messaging": "off", "routes": {"docs.find": "Find"}}, tmp_path=tmp_path)
    r.register_orchestrator("Find", _Orch())
    assert r.route({"event_type": "docs.find"}) == {"status": "completed"}


def test_first_route_runs_check_routes_when_the_app_did_not(tmp_path):
    r = _router({"messaging": "off", "routes": {"docs.find": "Find", "docs.index": "Index"}}, tmp_path=tmp_path)
    r.register_orchestrator("Find", _Orch())                          # Index never registered, check_routes never called
    with pytest.raises(LookupError, match="Index"):
        r.route({"event_type": "docs.find"})
