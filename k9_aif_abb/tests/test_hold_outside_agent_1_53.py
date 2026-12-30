# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
Property (1.53.0): an agent can ask for a person, and nothing an agent or a caller does skips or overrides a review.
Every test ends at the payment step: it must not have run.
"""
import asyncio

import pytest

from k9_aif_abb.k9_agents.rules.k9_rules_agent import K9RulesAgent
from k9_aif_abb.k9_core.agent.base_agent import BaseAgent
from k9_aif_abb.k9_core.governance.agent_run import governance_decides
from k9_aif_abb.k9_core.orchestration.base_orchestrator import BaseOrchestrator
from k9_aif_abb.k9_core.orchestration.hil_signal import RequiresHIL
from k9_aif_abb.k9_core.router.k9_event_router import K9EventRouter
from k9_aif_abb.k9_squad.base_squad import BaseSquad
from k9_aif_abb.k9_storage.routing_state_store import RoutingStateStore
from k9_aif_abb.k9_storage.sqlite_database_storage import SQLiteDatabaseStorage

PAID = []


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.setenv("K9_ENV", "test")
    PAID.clear()


class Reader(BaseAgent):
    layer = "Reader"

    def execute(self, payload):
        return {"output": "read", "claim": {"amount": payload.get("amount", 90000)}}


class Pay(BaseAgent):
    layer = "Pay"

    def execute(self, payload):
        PAID.append(payload.get("Reader"))
        return {"output": "paid"}


class Says(BaseAgent):
    """An agent that returns what its config says."""
    layer = "Says"

    def execute(self, payload):
        return self.config["says"]


def rules(cls=K9RulesAgent, **cfg):
    return cls(config={"rules_agent": {"rules": [
        {"name": "limit", "when": "Reader.claim.amount > 1000", "then": "hil", "reason": "over the limit"},
        {"name": "tiny", "when": "Reader.claim.amount < 5", "then": "decline", "reason": "too small"}], **cfg}})


def squad(agents, flow=None):
    s = BaseSquad(squad_id="Claims", agents=agents)
    s.flow = flow or [{"agent": type(a).__name__} for a in agents]
    return s


FLOW = [{"agent": "Reader"}, {"agent": "K9RulesAgent", "result_key": "rules"},
        {"agent": "Pay", "approved_by": "rules"}]


# ── a block or hold governance raised inside the agent's own run ─────────────────────────────────

def _swallower(exc, instead=None, stream=False):
    class Swallow(BaseAgent):
        layer = "Swallow"

        def execute(self, payload):
            try:
                with governance_decides():
                    raise exc
            except Exception:
                pass
            if instead:
                raise instead
            return {"output": "fine"}
    return Swallow()


@pytest.mark.parametrize("exc", [RequiresHIL("doubtful picture"), PermissionError("attack in the picture")])
@pytest.mark.parametrize("instead", [None, ValueError("something else")])
def test_a_swallowed_hold_or_block_is_raised_again(exc, instead):
    with pytest.raises(type(exc)) as got:
        squad([_swallower(exc, instead), Pay()]).execute({})
    assert got.value is exc and PAID == []


def test_a_hold_does_not_stand_for_a_block():
    block = PermissionError("attack")
    with pytest.raises(PermissionError):
        squad([_swallower(block, RequiresHIL("let a person see it")), Pay()]).execute({})


def test_a_nested_agents_hold_reaches_the_squad():
    class Inner(BaseAgent):
        layer = "Inner"

        def execute(self, payload):
            raise RequiresHIL("inner needs a person")

    class Outer(BaseAgent):
        layer = "Outer"

        def execute(self, payload):
            try:
                Inner().execute(payload)
            except Exception:
                return {"output": "carried on"}

    with pytest.raises(RequiresHIL, match="inner needs a person"):
        squad([Outer(), Pay()]).execute({})
    assert PAID == []


def test_an_async_agent_and_a_streaming_agent_cannot_swallow_it_either():
    def swallow():
        try:
            with governance_decides():
                raise RequiresHIL("doubt")
        except Exception:
            pass

    class Async(BaseAgent):
        layer = "Async"

        async def execute(self, payload):
            swallow()
            return {"output": "fine"}

    class Stream(BaseAgent):
        layer = "Stream"

        def execute(self, payload):
            return {}

        def execute_stream(self, payload):
            swallow()
            yield "fine"

    with pytest.raises(RequiresHIL):
        asyncio.run(Async().execute({}))
    with pytest.raises(RequiresHIL):
        list(Stream().execute_stream({}))


def test_a_model_calls_own_governance_is_noted(monkeypatch):
    """The real path: llm_invoke() with governance.scope per_call blocks; the agent catches it and carries on."""
    from k9_aif_abb.k9_inference.models.inference_request import InferenceRequest
    from k9_aif_abb.k9_utils import llm_invoke as mod

    class Blocks:
        def pre_process(self, payload, ctx=None):
            raise PermissionError("blocked on the model call")

    monkeypatch.setattr(mod, "_call_governance", lambda config, request: Blocks())

    class Caller(BaseAgent):
        layer = "Caller"

        def execute(self, payload):
            try:
                mod.llm_invoke(self.config, InferenceRequest(prompt="x", task_type="general"))
            except Exception:
                return {"output": "[stub]"}

    with pytest.raises(PermissionError, match="blocked on the model call"):
        squad([Caller(), Pay()]).execute({})
    assert PAID == []


# ── an agent asks for a person ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("says", [
    {"output": "x", "requires_hil": True}, {"output": "x", "requires_hil": "yes"}, {"output": {"requires_hil": True}},
    {"output": '{"requires_hil": "the dates disagree"}'}, {"output": "x", "requires_hil": {"reason": "odd invoice"}},
    {"output": {"requires_hil": True}, "requires_hil": False}])
def test_an_agents_request_is_a_hold_before_the_next_step(says):
    with pytest.raises(RequiresHIL):
        squad([Says(config={"says": says}), Pay()]).execute({})
    assert PAID == []


@pytest.mark.parametrize("no", [False, "false", "no", 0])
def test_not_asking_clears_nothing(no):
    s = squad([Reader(), Says(config={"says": {"output": "ok", "requires_hil": no}}), rules(), Pay()],
              [{"agent": "Reader"}, {"agent": "Says"}, {"agent": "K9RulesAgent", "result_key": "rules"}, {"agent": "Pay"}])
    with pytest.raises(RequiresHIL, match="over the limit"):
        s.execute({})
    assert PAID == []


@pytest.mark.parametrize("says", [{"output": "[stub] no model"}, {}, {"output": '{"requires_hil": null}'},
                                  {"output": "x", "requires_hil": "  "}])
def test_a_required_answer_that_is_missing_is_a_hold(says):
    flow = [{"agent": "Says", "review_answer": "required"}, {"agent": "Pay"}]
    with pytest.raises(RequiresHIL, match="no usable answer"):
        squad([Says(config={"says": says}), Pay()], flow).execute({})
    assert PAID == []


def test_the_agent_does_not_choose_the_queue():
    with pytest.raises(RequiresHIL) as held:
        squad([Says(config={"says": {"requires_hil": {"reason": "r", "queue": "nobody-looks-here"}}}), Pay()],
              [{"agent": "Says", "hil_queue": "claims"}, {"agent": "Pay"}]).execute({})
    assert held.value.queue == "claims"


# ── results belong to the squad ──────────────────────────────────────────────────────────────────

def test_an_agent_cannot_change_what_an_earlier_step_returned():
    kept = {}

    class Tamper(BaseAgent):
        layer = "Tamper"

        def execute(self, payload):
            payload["Reader"]["claim"]["amount"] = 1
            payload["order"]["amount"] = 1
            kept["mine"] = {"output": {"decision": "none"}}
            return kept["mine"]

    class Later(BaseAgent):
        layer = "Later"

        def execute(self, payload):
            kept["mine"]["output"]["decision"] = "allow"      # through the reference it kept
            return {"output": "x"}

    order = {"order": {"amount": 90000}}
    out = squad([Reader(), Tamper(), Later()]).execute(order)
    assert out["Reader"]["claim"]["amount"] == 90000 and order["order"]["amount"] == 90000
    assert out["Tamper"]["output"]["decision"] == "none"


def test_objects_in_the_payload_are_still_shared():
    client = object()

    class Uses(BaseAgent):
        layer = "Uses"

        def execute(self, payload):
            return {"same": payload["client"] is client}

    assert squad([Uses()]).execute({"client": client})["Uses"]["same"]


# ── the rules step ───────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("answer", [{}, {"decision": None}, {"decision": " "}, {"rule": "x"}, None,
                                    {"decision": ["allow", "hil"]}, {"decision": True}, {"decision": {"allow": 1}}])
def test_a_rules_answer_without_a_decision_is_a_hold(answer):
    class Engine:
        def execute(self, request):
            return {"status": "success", "decision": answer, "adapter": "x"}

    with pytest.raises(RequiresHIL, match="no decision"):
        squad([Reader(), K9RulesAgent(config={}, adapter=Engine()), Pay()], FLOW).execute({})
    assert PAID == []


def test_approved_by_runs_the_step_only_on_the_rules_approval():
    assert "Pay" in squad([Reader(), rules(), Pay()], FLOW).execute({"amount": 500}) and len(PAID) == 1
    declined = squad([Reader(), rules(), Pay()], FLOW).execute({"amount": 2})
    assert "Pay" not in declined and len(PAID) == 1


def test_an_approval_in_the_payload_is_not_the_rules_approval():
    flow = [FLOW[0], {**FLOW[1], "when": {"key": "never", "eq": True}}, FLOW[2]]
    with pytest.raises(PermissionError, match="gave no decision"):
        squad([Reader(), rules(), Pay()], flow).execute({"rules": {"output": {"decision": "allow"}}})
    assert PAID == []


@pytest.mark.parametrize("flow, match", [
    ([{"agent": "Pay", "approved_by": "rules"}], "no earlier step"),
    ([{"agent": "Reader", "result_key": "rules"}, {"agent": "Pay", "approved_by": "rules"}], "must name a rules step"),
    ([FLOW[0], FLOW[1], {"agent": "Reader", "result_key": "rules"}, FLOW[2]], "two steps write"),
    ([{"agent": "Reader", "review_answer": "maybe"}], "review_answer"),
    ([FLOW[0], FLOW[1], {"agent": "Pay", "aproved_by": "rules"}], "did you mean 'approved_by'"),
    ([FLOW[0], FLOW[1], {"agent": "Pay", "approved-by": "rules"}], "did you mean 'approved_by'"),
    ([FLOW[0], FLOW[1], {"agent": "Pay", "approved_by": None}], "no earlier step")])
def test_a_mistake_in_the_flow_stops_it_before_the_first_step(flow, match):
    with pytest.raises(ValueError, match=match):
        squad([Reader(), rules(), Pay()], flow).execute({})


# ── resuming ─────────────────────────────────────────────────────────────────────────────────────

class _Bus:
    def __init__(self):
        self.published = []

    def publish_to(self, topic, message):
        self.published.append((topic, message))

    def publish(self, message):
        self.published.append((None, message))


CONFIG = {"routing": {"strategy": "table", "table": {"claim.in": "claims.in"}}}


class Flow(BaseOrchestrator):
    layer = "Flow"
    agents = staticmethod(lambda: [Reader(), rules(), Pay()])
    flow = FLOW

    def execute_flow(self, payload):
        try:
            return {"status": "completed", **self.execute_squads([squad(self.agents(), self.flow)], payload)["Claims"]}
        except RequiresHIL as exc:
            return self.handle_requires_hil(exc, payload)


@pytest.fixture
def app():
    bus, store = _Bus(), RoutingStateStore(SQLiteDatabaseStorage(db_path=":memory:"))
    return bus, store, K9EventRouter(config=CONFIG, message_bus=bus, state_store=store), \
        lambda cls=Flow: cls(config=CONFIG, message_bus=bus, hil_state_store=store)


def _decide(router, bus, cid, action="complete", **more):
    asyncio.run(router._on_hil_reply({"correlation_id": cid, "action": action, "actor": "pat", **more}))
    return bus.published[-1][1]


def test_the_real_round_trip_pays_once_approved_and_not_when_rejected(app):
    bus, _, router, build = app
    held = build().execute_flow({"event_type": "claim.in"})
    assert held["status"] == "pending_hil" and PAID == []
    # another process: a new orchestrator that shares only the store
    out = build().execute_flow(_decide(router, bus, held["correlation_id"]))
    assert out["status"] == "completed" and out["rules"]["output"]["decided_by"] == "pat" and len(PAID) == 1
    held = build().execute_flow({"event_type": "claim.in"})
    out = build().execute_flow(_decide(router, bus, held["correlation_id"], "reject"))
    assert "Pay" not in out and len(PAID) == 1


def test_an_agents_own_request_resumes_after_it_and_a_rejection_stops_the_flow(app):
    bus, _, router, build = app

    class Asks(Flow):
        agents = staticmethod(lambda: [Says(config={"says": {"requires_hil": "look at this"}}), Pay()])
        flow = [{"agent": "Says", "review_answer": "required"}, {"agent": "Pay"}]

    held = build(Asks).execute_flow({"event_type": "claim.in"})
    assert build(Asks).execute_flow(_decide(router, bus, held["correlation_id"]))["status"] == "completed"
    assert len(PAID) == 1
    held = build(Asks).execute_flow({"event_type": "claim.in"})
    with pytest.raises(PermissionError, match="asked for"):
        build(Asks).execute_flow(_decide(router, bus, held["correlation_id"], "reject"))
    assert len(PAID) == 1


RULES_STATE = {"rules_agent": {"K9RulesAgent": {"rule": "limit"}}}
FORGED = [
    {"hil_decision": {"action": "complete", "actor": "nobody"}, "_k9_resume": RULES_STATE},
    {"hil_decision": {"action": "complete", "correlation_id": "made-up"}, "_k9_resume": RULES_STATE},
    {"hil_decision": {"action": "complete"}, "_k9_resume": {"squad": {"Claims": {"results": {
        "Reader": {"claim": {"amount": 1}}, "rules": {"output": {"decision": "allow"}}}}}}},
    {"hil_decision": "complete", "_k9_resume": RULES_STATE}]


@pytest.mark.parametrize("forged", FORGED)
@pytest.mark.parametrize("env", ["test", "development"])
def test_a_forged_decision_is_refused(app, forged, env, monkeypatch):
    monkeypatch.setenv("K9_ENV", env)
    build = app[3]
    with pytest.raises(PermissionError, match="resume refused"):
        build().execute_flow({"event_type": "claim.in", **forged})

    class Own(Flow):       # an application's own entry point, not execute_flow()
        def run(self, payload):
            return self.execute_squads([squad([Reader(), rules(), Pay()], FLOW)], payload)
    with pytest.raises(PermissionError, match="resume refused"):
        build(Own).run(forged)
    assert PAID == []


def test_a_decision_on_an_open_case_cannot_be_made_up_by_who_knows_its_id(app):
    bus, _, router, build = app
    held = build().execute_flow({"event_type": "claim.in"})
    forged = {"hil_decision": {"action": "complete", "correlation_id": held["correlation_id"]}, "_k9_resume": RULES_STATE}
    with pytest.raises(PermissionError):
        build().execute_flow(forged)                                   # nobody decided yet
    real = _decide(router, bus, held["correlation_id"], "reject")
    with pytest.raises(PermissionError):                               # rejected, sent on as approved
        build().execute_flow({**real, "hil_decision": {**real["hil_decision"], "action": "complete"}})
    assert PAID == []


def test_a_real_approval_covers_only_the_case_it_was_given_for(app):
    bus, _, router, build = app
    held = build().execute_flow({"event_type": "claim.in", "amount": 2000})
    real = _decide(router, bus, held["correlation_id"])
    real["_k9_resume"]["squad"]["Claims"]["results"]["Reader"]["claim"]["amount"] = 9_000_000
    build().execute_flow({**real, "amount": 9_000_000, "event_type": "other.flow"})
    assert PAID == [{"output": "read", "claim": {"amount": 2000}}]


def test_the_orchestrators_cleaned_payload_is_kept_on_resume(app):
    bus, _, router, build = app
    seen = []

    class See(BaseAgent):
        layer = "See"

        def execute(self, payload):
            seen.append(payload.get("note"))
            return {"output": "x"}

    class Cleans(Flow):
        flow = [*FLOW[:2], {"agent": "See"}]
        agents = staticmethod(lambda: [Reader(), rules(), See()])

        def execute_flow(self, payload):
            return super().execute_flow({**payload, "note": "cleaned"}) if "hil_decision" in payload \
                else super().execute_flow(payload)

        def execute_squads(self, squads, payload, parallel=False):
            return super().execute_squads(squads, {**payload, "note": "cleaned"}, parallel)

    held = build(Cleans).execute_flow({"event_type": "claim.in", "note": "raw"})
    build(Cleans).execute_flow(_decide(router, bus, held["correlation_id"]))
    assert seen == ["cleaned"]


def test_a_resume_state_without_a_decision_is_dropped(app):
    out = app[3]().execute_flow({"event_type": "claim.in", "amount": 500, "_k9_resume": RULES_STATE})
    assert out["status"] == "completed"


# ── one approval, one use ────────────────────────────────────────────────────────────────────────

def test_a_valid_approval_cannot_be_replayed(app):
    bus, _, router, build = app
    held = build().execute_flow({"event_type": "claim.in"})
    real = _decide(router, bus, held["correlation_id"])
    build().execute_flow(real)
    assert len(PAID) == 1
    with pytest.raises(PermissionError, match="already used"):
        build().execute_flow(real)
    n = len(bus.published)
    asyncio.run(router._on_hil_reply({"correlation_id": held["correlation_id"], "action": "complete", "actor": "pat"}))
    assert len(bus.published) == n and len(PAID) == 1          # the reply delivered again re-routes nothing


def test_two_consumers_cannot_run_the_same_approval_at_once(app):
    bus, _, router, build = app
    inside = []

    class Slow(Flow):
        def execute_flow(self, payload):
            if "hil_decision" in payload and not inside:
                inside.append(1)
                with pytest.raises(PermissionError, match="still running"):
                    from contextvars import Context
                    Context().run(build().execute_flow, payload)      # another consumer: none of this call's context
            return super().execute_flow(payload)

    held = build(Slow).execute_flow({"event_type": "claim.in"})
    build(Slow).execute_flow(_decide(router, bus, held["correlation_id"]))
    assert inside and len(PAID) == 1


@pytest.mark.parametrize("fails, runs_again", [("Before", True), ("Pay", False)])
def test_a_failed_flow_may_run_again_only_until_the_approved_step_started(app, fails, runs_again):
    bus, _, router, build = app
    broken = [True]

    class Before(BaseAgent):
        layer = "Before"

        def execute(self, payload):
            if fails == "Before" and broken:
                raise ConnectionError("down")
            return {"output": "x"}

    class PayOnce(Pay):
        def execute(self, payload):
            super().execute(payload)
            if fails == "Pay" and broken:
                raise ConnectionError("no answer from the bank")
            return {"output": "paid"}

    class F(Flow):
        agents = staticmethod(lambda: [Reader(), rules(), Before(), PayOnce()])
        flow = [*FLOW[:2], {"agent": "Before"}, {"agent": "PayOnce", "approved_by": "rules"}]

    held = build(F).execute_flow({"event_type": "claim.in"})
    real = _decide(router, bus, held["correlation_id"])
    with pytest.raises(ConnectionError):
        build(F).execute_flow(real)
    broken.clear()
    if runs_again:
        build(F).execute_flow(real)
    else:
        with pytest.raises(PermissionError, match="already used"):
            build(F).execute_flow(real)
    assert len(PAID) == 1


def test_an_old_approval_is_refused_and_an_old_rejection_counts(app):
    bus, _, router, build = app
    held = build().execute_flow({"event_type": "claim.in"})
    with pytest.raises(PermissionError, match="older than 72 hours"):
        build().execute_flow(_decide(router, bus, held["correlation_id"], decided_at="2026-01-01T00:00:00+00:00"))
    held = build().execute_flow({"event_type": "claim.in"})
    out = build().execute_flow(_decide(router, bus, held["correlation_id"], "reject",
                                       decided_at="2026-01-01T00:00:00+00:00"))
    assert out["rules"]["output"]["decision"] == "rejected" and PAID == []


# ── who decided ──────────────────────────────────────────────────────────────────────────────────

class NeedsManager(Flow):
    def execute_flow(self, payload):
        try:
            return self.execute_squads([squad(self.agents(), self.flow)], payload)["Claims"]
        except RequiresHIL as exc:
            exc.set_task_fields(required_role="manager")
            return self.handle_requires_hil(exc, payload)


@pytest.mark.parametrize("role", [None, "worker", "owner", ""])
def test_an_approval_by_the_wrong_role_does_not_resume(app, role):
    from k9_aif_abb.k9_core.messaging.delivery import PermanentMessageError
    bus, _, router, build = app
    cid = build(NeedsManager).execute_flow({"event_type": "claim.in"})["correlation_id"]
    n = len(bus.published)
    with pytest.raises(PermanentMessageError, match="needs a manager"):
        _decide(router, bus, cid, actor_role=role)
    assert len(bus.published) == n
    build(NeedsManager).execute_flow(_decide(router, bus, cid, actor_role="manager"))      # still open for who may
    assert len(PAID) == 1


@pytest.mark.parametrize("change", [{"signature": None}, {"signature": "hmac-sha256:00"}, {"action": "complete"},
                                    {"actor": "boss"}, {"actor_role": "admin"}, {"correlation_id": "OTHER"},
                                    {"decided_at": "2027-01-01T00:00:00+00:00"}])
def test_a_reply_changed_after_hil_signed_it_does_not_resume(app, change, monkeypatch):
    from k9_aif_abb.k9_core.messaging.delivery import PermanentMessageError
    from k9_aif_abb.k9_core.orchestration.hil_reply_signature import SECRET_ENV, signature_of
    monkeypatch.setenv(SECRET_ENV, "test-secret")
    bus, _, router, build = app
    cid = build().execute_flow({"event_type": "claim.in"})["correlation_id"]
    other = build().execute_flow({"event_type": "claim.in"})["correlation_id"]
    reply = {"correlation_id": cid, "action": "reject", "actor": "pat", "actor_role": "worker"}
    reply["signature"] = signature_of(reply, "test-secret")
    n = len(bus.published)
    change = {k: (other if v == "OTHER" else v) for k, v in change.items()}
    with pytest.raises(PermanentMessageError, match="not signed"):
        asyncio.run(router._on_hil_reply({**reply, **change}))
    assert len(bus.published) == n
    asyncio.run(router._on_hil_reply(reply))
    assert len(bus.published) == n + 1


def test_unsigned_replies_are_never_accepted_silently(app, caplog, monkeypatch):
    router = app[2]
    with caplog.at_level("WARNING"):
        router._announce_reply_security()
    assert "not checked for a signature" in caplog.text
    strict = K9EventRouter(config={"routing": {**CONFIG["routing"], "hil": {"require_signed_replies": True}}},
                           message_bus=app[0], state_store=app[1])
    with pytest.raises(RuntimeError, match="K9_HIL_REPLY_SECRET"):
        strict._announce_reply_security()


# ── the approved transaction, at the moment it runs ──────────────────────────────────────────────

APPROVES = {"claim_id": "claim.id", "amount": "claim.amount", "currency": "claim.currency",
            "recipient": "claim.recipient", "account": "claim.account"}
CLAIM = {"id": "C-1", "amount": 500, "currency": "USD", "recipient": "Acme Repairs", "account": "A"}
LEDGER = []


def _money(**tx):
    """The payment system: what it is asked to do is what the ledger shows."""
    require_approved("pay", **tx)
    LEDGER.append(tx)


class PayClaim(BaseAgent):
    layer = "PayClaim"
    requires_approval = True

    def execute(self, payload):
        c = {**payload["claim"], **(payload.get("Edits") or {}).get("claim", {})}
        for _ in range(self.config.get("times", 1)):
            _money(claim_id=c["id"], amount=c["amount"], currency=c["currency"], recipient=c["recipient"],
                   account=c["account"])
        return {"output": "paid"}


from k9_aif_abb.k9_core.governance.approval import require_approved  # noqa: E402


def _pay_flow(edits=None, times=1, limit=100):
    cfg = {"rules": [{"name": "limit", "when": f"claim.amount > {limit}", "then": "hil"}], "approves": APPROVES}

    class Edits(BaseAgent):
        """After the approval, before the payment: hands on a changed copy of the claim."""
        layer = "Edits"

        def execute(self, payload):
            payload["claim"].update(edits or {})
            return {"claim": edits or {}}

    class F(Flow):
        agents = staticmethod(lambda: [K9RulesAgent(config={"rules_agent": cfg}), Edits(), PayClaim(config={"times": times})])
        flow = [{"agent": "K9RulesAgent", "result_key": "rules"}, {"agent": "Edits"},
                {"agent": "PayClaim", "approved_by": "rules"}]
    return F


@pytest.fixture(autouse=True)
def _ledger():
    LEDGER.clear()


@pytest.mark.parametrize("by_person", [True, False])
@pytest.mark.parametrize("edits", [None, {"account": "B"}, {"amount": 900}, {"amount": "500"}, {"currency": "EUR"},
                                   {"recipient": "Someone Else"}, {"id": "C-2"}])
def test_only_the_approved_transaction_is_paid(app, edits, by_person):
    """A person (or the rules) approves $500 to account A; an agent then changes a field."""
    bus, _, router, build = app
    flow = _pay_flow(edits, limit=100 if by_person else 10_000)
    payload = {"event_type": "claim.in", "claim": dict(CLAIM)}

    def run():
        if not by_person:
            return build(flow).execute_flow(payload)
        held = build(flow).execute_flow(payload)
        task = next(m for t, m in bus.published if t and t.startswith("hil.requests"))
        assert task["payload"]["approves"] == {**{k: CLAIM[k] for k in ("amount", "currency", "recipient", "account")},
                                               "claim_id": "C-1"}      # the person sees exactly what they approve
        return build(flow).execute_flow(_decide(router, bus, held["correlation_id"]))

    if edits is None:
        run()
        assert LEDGER == [{"claim_id": "C-1", "amount": 500, "currency": "USD", "recipient": "Acme Repairs", "account": "A"}]
        return
    with pytest.raises(PermissionError, match="not the approved transaction") as refused:
        run()
    assert LEDGER == [] and "Someone Else" not in str(refused.value)


def test_one_approval_pays_once_even_inside_the_step(app):
    with pytest.raises(PermissionError, match="already used"):
        app[3](_pay_flow(times=2, limit=10_000)).execute_flow({"event_type": "claim.in", "claim": dict(CLAIM)})
    assert len(LEDGER) == 1


def test_a_transaction_the_rules_could_not_read_is_a_hold(app):
    claim = {k: v for k, v in CLAIM.items() if k != "account"}
    out = app[3](_pay_flow(limit=10_000)).execute_flow({"event_type": "claim.in", "claim": claim})
    assert out["status"] == "pending_hil" and LEDGER == []


def test_payment_outside_the_approved_step_is_refused():
    payload = {"claim": dict(CLAIM), "rules": {"output": {"decision": "allow", "approved": CLAIM}}}
    with pytest.raises(PermissionError, match="approved_by"):              # called directly
        PayClaim().execute(payload)
    with pytest.raises(PermissionError, match="approved_by"):              # a flow that forgot approved_by
        squad([PayClaim()]).execute(payload)

    class Caller(BaseAgent):
        layer = "Caller"

        def execute(self, payload):
            return PayClaim().execute(payload)
    with pytest.raises(PermissionError, match="approved_by"):              # through another agent
        squad([Caller()]).execute(payload)
    with pytest.raises(PermissionError, match="not inside a step"):        # the tool itself
        _money(claim_id="C-1", amount=500, currency="USD", recipient="Acme Repairs", account="A")
    quiet = PayClaim()
    quiet.requires_approval = False                                        # switched off on the instance
    with pytest.raises(PermissionError, match="approved_by"):
        quiet.execute(payload)
    assert LEDGER == []


def test_an_existing_store_gets_the_new_columns(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE hil_pending (correlation_id VARCHAR PRIMARY KEY, orchestrator_module VARCHAR NOT NULL, "
               "orchestrator_class VARCHAR NOT NULL, reply_to VARCHAR NOT NULL, reason TEXT, priority VARCHAR, "
               "payload JSON, status VARCHAR, created_at DATETIME, resolved_at DATETIME, decision JSON, resuming_at DATETIME)")
    db.execute("INSERT INTO hil_pending (correlation_id, orchestrator_module, orchestrator_class, reply_to, payload, "
               "status) VALUES ('waiting', 'm', 'c', 'r', '{\"event_type\": \"claim.in\", \"amount\": 500}', 'pending')")
    db.commit()
    db.close()
    bus, store = _Bus(), RoutingStateStore(SQLiteDatabaseStorage(db_path=str(path)))
    router = K9EventRouter(config=CONFIG, message_bus=bus, state_store=store)
    real = _decide(router, bus, "waiting")          # a case that was open when the application was upgraded
    out = Flow(config=CONFIG, message_bus=bus, hil_state_store=store).execute_flow(real)
    assert out["status"] == "completed"
