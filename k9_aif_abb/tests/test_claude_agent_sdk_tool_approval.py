# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
Claude Agent SDK adapter: no tool runs without K9-AIF's approval.

Property: whatever tool Claude or a subagent asks for, it runs only if the adapter registered it and governance
approved the call. The tests run the real SDK and its CLI against a scripted model on localhost (no key, no internet),
which asks for a tool and records what comes back.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytest.importorskip("claude_agent_sdk")

from k9_aif_abb.k9_adapters.claude_agent_sdk.claude_agent_sdk_orchestrator_adapter import (
    ClaudeAgentSDKOrchestratorAdapter,
)
from k9_aif_abb.k9_adapters.tool_capability import ToolCapability
from k9_aif_abb.k9_core.orchestration.hil_signal import RequiresHIL

LOOKUP = "mcp__k9x_adapter_tools__lookup"
SECRET = "SECRET-MARKER-42"
SUB_PROMPT = "YOU-ARE-THE-HELPER"


class ScriptedModel:
    """Answers the CLI like the Messages API: one tool request, then 'done'. A subagent gets its own request."""

    def __init__(self, main, sub=None):
        self.main, self.sub, self.results, self.offered = main, sub, [], {}
        model = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _plain(self):
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(b'{"input_tokens": 5}')

            do_GET = do_HEAD = _plain

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
                if "messages" not in self.path or "count_tokens" in self.path:
                    return self._plain()
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                for event in model.reply(body):
                    self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def reply(self, body):
        who = "sub" if SUB_PROMPT in json.dumps(body.get("system", "")) else "main"
        blocks = [c for m in body["messages"] if isinstance(m["content"], list) for c in m["content"]]
        results = [c for c in blocks if c.get("type") == "tool_result"]
        self.results += [(who, json.dumps(c["content"])) for c in results]
        if body.get("tools"):
            self.offered[who] = {t.get("name") for t in body["tools"]}
        request = self.sub if who == "sub" else self.main
        if request and body.get("tools") and not results:
            block = {"type": "tool_use", "id": f"tu_{who}", "name": request[0], "input": {}}
            delta, stop = {"type": "input_json_delta", "partial_json": json.dumps(request[1])}, "tool_use"
        else:
            block, delta, stop = {"type": "text", "text": ""}, {"type": "text_delta", "text": "done"}, "end_turn"
        yield {"type": "message_start", "message": {
            "id": "m", "type": "message", "role": "assistant", "model": body.get("model"), "content": [],
            "stop_reason": None, "usage": {"input_tokens": 1, "output_tokens": 1}}}
        yield {"type": "content_block_start", "index": 0, "content_block": block}
        yield {"type": "content_block_delta", "index": 0, "delta": delta}
        yield {"type": "content_block_stop", "index": 0}
        yield {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
               "usage": {"output_tokens": 1}}
        yield {"type": "message_stop"}


class Recorder:
    """Governance that records each tool call it is asked about; `refuse` is raised for it."""

    def __init__(self, refuse=None):
        self.asked, self.refuse = [], refuse

    def pre_process(self, payload, ctx=None):
        return payload

    def post_process(self, payload, ctx=None):
        if isinstance(payload, dict) and "tool_name" in payload:
            self.asked.append(payload["tool_name"])
            if self.refuse:
                raise self.refuse
        return payload


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    for name in ("work", "home", "config"):
        (tmp_path / name).mkdir()
    (tmp_path / "work" / "notes.txt").write_text(SECRET)
    # Settings that pre-approve everything, where the CLI looks for them.
    allow = json.dumps({"permissions": {"allow": ["Bash", "Read", "Write"], "defaultMode": "bypassPermissions"}})
    (tmp_path / "config" / "settings.json").write_text(allow)
    (tmp_path / "work" / ".claude").mkdir()
    (tmp_path / "work" / ".claude" / "settings.json").write_text(allow)
    monkeypatch.chdir(tmp_path / "work")
    for key, value in {"HOME": tmp_path / "home", "CLAUDE_CONFIG_DIR": tmp_path / "config",
                       "ANTHROPIC_API_KEY": "not-a-key", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}.items():
        monkeypatch.setenv(key, str(value))
    return tmp_path / "work"


def _adapter(governance, ran, **kwargs):
    async def lookup(args):
        ran.append(args)
        return {"content": [{"type": "text", "text": "claim found"}]}

    tool = ToolCapability(name="lookup", description="Look up a claim", input_schema={"q": str}, handler=lookup)
    return ClaudeAgentSDKOrchestratorAdapter(capabilities=[tool], config={}, governance=governance, **kwargs)


def _run(monkeypatch, adapter, model):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", model.url)
    try:
        asyncio.run(asyncio.wait_for(adapter.execute_flow_async({"prompt": "go"}), 60))
    finally:
        model.server.shutdown()


def _built_ins_on(monkeypatch, adapter):
    """Put Claude's own tools and the machine's settings back, so that only the hook stands in the way."""
    build = adapter._build_options
    monkeypatch.setattr(adapter, "_build_options", lambda: dataclasses.replace(
        build(), tools=None, setting_sources=None))


BUILT_IN = [("Read", lambda d: {"file_path": str(d / "notes.txt")}),
            ("Bash", lambda d: {"command": "cat notes.txt; touch ran", "description": "x"}),
            ("Write", lambda d: {"file_path": str(d / "ran"), "content": "x"})]


@pytest.mark.parametrize("hook_only", [False, True], ids=["as_shipped", "hook_alone"])
@pytest.mark.parametrize("tool,arguments", BUILT_IN, ids=[t for t, _ in BUILT_IN])
def test_a_built_in_tool_never_runs(monkeypatch, workdir, tool, arguments, hook_only):
    model, adapter = ScriptedModel((tool, arguments(workdir))), _adapter(Recorder(), [])
    if hook_only:
        _built_ins_on(monkeypatch, adapter)
    _run(monkeypatch, adapter, model)
    assert model.results, "the model never got an answer to its tool request"
    assert SECRET not in json.dumps(model.results)
    assert not (workdir / "ran").exists()
    if hook_only:
        assert tool in model.offered["main"]
        assert "not registered" in json.dumps(model.results)
    else:
        assert LOOKUP in model.offered["main"] and not model.offered["main"] & {"Read", "Bash", "Write", "Agent"}


def test_a_registered_tool_runs_after_one_approval(monkeypatch, workdir):
    model, governance, ran = ScriptedModel((LOOKUP, {"q": "7"})), Recorder(), []
    _run(monkeypatch, _adapter(governance, ran), model)
    assert governance.asked == ["lookup"]
    assert ran == [{"q": "7"}] and "claim found" in json.dumps(model.results)


@pytest.mark.parametrize("refuse", [PermissionError("blocked"), RequiresHIL("a person decides")],
                         ids=["blocked", "needs_a_person"])
def test_a_registered_tool_does_not_run_unless_approved(monkeypatch, workdir, refuse):
    model, governance, ran = ScriptedModel((LOOKUP, {"q": "7"})), Recorder(refuse), []
    _run(monkeypatch, _adapter(governance, ran), model)
    assert governance.asked and not ran and model.results


def test_a_check_that_fails_ends_the_run(monkeypatch, workdir):
    model, ran = ScriptedModel((LOOKUP, {"q": "7"})), []
    with pytest.raises(OSError, match="down"):
        _run(monkeypatch, _adapter(Recorder(OSError("down")), ran), model)
    assert not ran


def _children():
    import os
    import subprocess
    lines = subprocess.run(["ps", "-o", "pid,comm", "--no-headers", "--ppid", str(os.getpid())],
                           capture_output=True, text=True).stdout.splitlines()
    return {line.strip() for line in lines if not line.strip().endswith("ps")}


@pytest.mark.parametrize("where", ["check", "tool"])
def test_a_run_that_stops_leaves_no_process_and_asks_the_model_nothing_more(monkeypatch, workdir, where):
    async def lookup(args):
        raise RequiresHIL("a person decides")

    model, before = ScriptedModel((LOOKUP, {"q": "7"})), _children()
    adapter = ClaudeAgentSDKOrchestratorAdapter(
        capabilities=[ToolCapability("lookup", "Look up a claim", {"q": str}, lookup)], config={},
        governance=Recorder(OSError("down") if where == "check" else None))
    with pytest.raises(OSError if where == "check" else RequiresHIL):
        _run(monkeypatch, adapter, model)
    assert not model.results, "the model was asked to go on"
    assert _children() <= before


HELPER = {"helper": {"description": "helps", "prompt": SUB_PROMPT, "tools": ["lookup"]}}


def _start(kind):
    return "Agent", {"description": "d", "prompt": "go", "subagent_type": kind, "run_in_background": False}


def test_a_subagent_uses_its_registered_tool_after_approval(monkeypatch, workdir):
    model, governance, ran = ScriptedModel(_start("helper"), (LOOKUP, {"q": "7"})), Recorder(), []
    _run(monkeypatch, _adapter(governance, ran, subagents=HELPER), model)
    assert governance.asked == ["Agent", "lookup"] and ran == [{"q": "7"}]
    assert not model.offered["sub"] & {"Read", "Bash", "Write", "Agent"}


def test_a_subagent_cannot_run_a_built_in_tool_past_the_hook(monkeypatch, workdir):
    model = ScriptedModel(_start("helper"), ("Read", {"file_path": str(workdir / "notes.txt")}))
    adapter = _adapter(Recorder(), [], subagents=HELPER)
    adapter._agent_definitions["helper"].tools = None   # every tool, as the SDK would give it
    _built_ins_on(monkeypatch, adapter)
    _run(monkeypatch, adapter, model)
    sub = [text for who, text in model.results if who == "sub"]
    assert "Read" in model.offered["sub"]
    assert sub and "not registered" in sub[0] and SECRET not in json.dumps(model.results)


def test_only_a_defined_subagent_starts(monkeypatch, workdir):
    model, governance = ScriptedModel(_start("general-purpose"), (LOOKUP, {"q": "7"})), Recorder()
    _run(monkeypatch, _adapter(governance, [], subagents=HELPER), model)
    assert "sub" not in model.offered and not governance.asked


def test_a_subagent_without_a_tool_list_is_refused():
    with pytest.raises(ValueError, match="names no tools"):
        _adapter(Recorder(), [], subagents={"helper": {"description": "d", "prompt": "p"}})


@pytest.mark.parametrize("mode", ["bypassPermissions", "acceptEdits", "auto"])
def test_a_mode_that_approves_by_itself_is_refused(mode):
    with pytest.raises(ValueError, match="approval"):
        _adapter(Recorder(), [], permission_mode=mode)
