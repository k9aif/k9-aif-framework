# CLAUDE.md — Claude Agent SDK Adapter (Package Level)

Framework-level conventions live in the K9-AIF root `CLAUDE.md`. This file covers only what is specific to this adapter package. Where both apply, framework conventions govern unless contradicted here explicitly.

Diagrams: `docs/block_diagram.puml` (simple view), `docs/context_diagram.puml` (full governance flow), `docs/class_diagram.puml` (class relationships).

---

## What this package is

An OOB adapter that lets a K9-AIF solution use the Claude Agent SDK's autonomous multi-turn tool-use loop, following the same `k9_adapters/<framework>/` shape as `k9_adapters/crewai/`. It is **not** a drop-in replacement for a native K9-AIF agent, and it does not claim to be one — see the conformance tier below before using it.

---

## The one decision that governs everything else in this package

**Conformance tier: action-governed, not fully-governed. This was a deliberate decision, not an oversight, made after exhausting every alternative.**

- **Action governance — full.** Ingress (`apply_pre_governance`), every tool call, the main agent's and a subagent's (`PreToolUse` hook and `can_use_tool` → `_approve()` → `approve_tool_call()`), final-output egress, Zero Trust, and audit trail (`publish_status` — `BaseOrchestrator`'s method, not `BaseAgent`'s `notify_monitor` (formerly `publish_event`); a real bug caught by the first live run, see "Verified facts" below) all genuinely apply. Verified from the SDK's own source, not assumed.
- **Inference governance — structurally impossible, not merely unimplemented.** The Claude Agent SDK's own model calls cannot be routed through `llm_invoke`/`K9ModelRouter`. There is no seam: no injectable client field on `ClaudeAgentOptions`, no base-URL override, `Transport` is raw process I/O, and Anthropic's own docs state this kind of redirection isn't permitted for third-party integrations. **Do not attempt to build a `k9x_litellm_bridge_adapter` equivalent for this package.** It would fabricate a hook that doesn't actually intercept anything.
- **Provider-agnosticism — does not apply to this adapter, permanently.** Unlike `llm_invoke`-routed agents (native, or CrewAI via `K9XLiteLLMBridgeAdapter`), this adapter's wrapped runtime is Claude-only by construction. Bedrock/Vertex/Azure Foundry are still Claude, just different hosting.

If a solution needs Claude access with full governance on both axes (inference included), the correct answer is **not** this package — it's a direct-API `BaseLLM` adapter calling the Messages API through `llm_invoke`, the same relationship Pet Store Agentic's `DirectApiDiagnosisAgent` has to `SdkDiagnosisAgent`. That path costs you Claude's autonomous tool-use loop (you write the loop yourself) in exchange for full governance. This package exists for the opposite tradeoff: Claude's own loop, with its actions safely contained even though its thinking isn't.

Do not blur this distinction in docs, comments, or future extensions of this package. State it, don't hide it.

---

## Verified facts (claude-agent-sdk 0.2.193 — re-verify if the pinned version changes)

- **`query()` requires `prompt` as an `AsyncIterable[dict]`, not `str`, whenever `can_use_tool` is set.** `_internal/client.py` raises `ValueError: can_use_tool callback requires streaming mode` if `prompt` is a plain string and `can_use_tool` is set -- and this adapter always sets `can_use_tool`, so `_run_query()` always has to build the single-message streaming shape, never the string path. That shape (`{"type": "user", "session_id": "", "message": {"role": "user", "content": prompt}, "parent_tool_use_id": None}`) is exactly what the SDK's own string-prompt branch builds internally -- read from `_internal/client.py`, not guessed. Second real bug the first live run caught, right after the `publish_status` one.
- **`BaseOrchestrator` has `publish_status(status, context)`, not `publish_event(event)` / `notify_monitor(event)`.** Those are `BaseAgent`-only; `BaseRouter` has neither. This package's first live run (real `query()` call, real tool call, real governance) crashed with `AttributeError: 'ClaudeAgentSDKOrchestratorAdapter' object has no attribute 'publish_event'` — every construction-time and mocked-governance test passed right up until that point, because none of them exercised `_execute_flow_governed()` all the way through. Fixed in `claude_agent_sdk_orchestrator_adapter.py`. The general lesson: mocked/construction tests prove wiring is plausible, not that it runs — this is exactly why the live smoke test (`tests/test_claude_agent_sdk_adapter_live.py`) exists as its own artifact, not a replacement for the mocked ones but a check they can't do.
- **No tool runs without K9-AIF's approval.** `_approve()` decides every call: an unregistered tool is denied, a registered one passes `approve_tool_call()` (`BaseAgentAdapter`: Zero Trust for `agent_tool:<name>`, then governance, under the capability's own name), and a check that fails or asks for a person is a denial. `can_use_tool` alone cannot promise this: the SDK skips it for calls it considers safe (a file read in the working directory, a read-only shell command). The `PreToolUse` hook runs for every call, before the SDK's own rules, and `on_failure="block"` makes it fail closed. An approval there is final, so a call is checked once. Proven with the real SDK and CLI over a scripted model: `tests/test_claude_agent_sdk_tool_approval.py`.
- **What a tool or a check raises ends the run with its own type** (`RequiresHIL` included). The SDK would hand it to Claude as text, so the adapter keeps it (`hold_tool_error()`), refuses further calls, tells the SDK to stop from its hooks (`continue_: False`) and raises it when `query()` has ended. Never leave `query()` early: closing it does not close the generator inside it that owns the CLI process, which then keeps running (`test_a_run_that_stops_leaves_no_process_and_asks_the_model_nothing_more`).
- **Claude's built-in tools are off** (`tools=[]`; only `Agent` when subagents are defined, and then only the defined ones start). `setting_sources=[]` and `strict_mcp_config=True` keep the machine's settings files, CLAUDE.md files and MCP servers out. `acceptEdits`, `auto` and `bypassPermissions` raise `ValueError`.
- **Subagent tool calls take the same path.** The hook fires inside a subagent too, tested with a subagent given every built-in tool: its `Read` was denied.
- **No inference-interception seam exists**, confirmed four independent ways: (1) no callable/client field among `ClaudeAgentOptions`'s ~40 fields — `model`/`fallback_model` are plain strings; (2) `Transport` (`_internal/transport.py`) is an internal, unstable API for raw process/network I/O with the CLI, not model invocation — confirmed by reading its actual abstract methods (`connect`, `write`, `read_messages`, `close`); (3) no `BASE_URL`/`ANTHROPIC_`-prefixed override logic anywhere in the installed package's own source; (4) Anthropic's official docs (`code.claude.com/docs/en/agent-sdk/overview`) list only Anthropic-sanctioned hosts (Bedrock, Vertex, Azure Foundry) as alternatives, all still Claude, and state third-party redirection of this kind isn't permitted.
- `AgentDefinition.tools: list[str] | None` — a subagent's tool list is independent of the top-level `ClaudeAgentOptions.allowed_tools`. This is exactly why construction-time validation (every subagent tool name must already be in `_capabilities`) is necessary — nothing in the SDK itself prevents a caller from handing a subagent a tool name the adapter never registered.
- **`allowed_tools` must NOT list a tool by its bare qualified name (`mcp__<server>__<tool>`), or `can_use_tool` is silently never invoked for it.** The SDK's own rule parser (`_whole_tool_allowed()` in `types.py`) treats an entry with no `(...)` specifier as a *whole-tool allow* — auto-approved before the callback is consulted, emitting `CanUseToolShadowedWarning`. This was this package's actual first-run behavior: `_build_options()` originally put every registered tool's qualified name in `allowed_tools`, which meant `can_use_tool` was **never being called at all** — the core encapsulation claim of this entire package was false in the shipped code until the first live run caught it (no `[governance] EGRESS` event for the tool call, only for final-output). Fixed by dropping `allowed_tools` from `_build_options()` entirely — `mcp_servers` alone makes a tool exist/callable, and with no whole-tool allow rule present, every call correctly falls through to `can_use_tool`. Re-verified live after the fix: a per-tool-call egress event now appears, and the test asserts on it programmatically (`test_claude_agent_sdk_adapter_live.py`'s `tool_call_egress_seen` check), not just via console log.
- **A subagent with no `tools` list inherits every tool the session has**, so the list is required. Names are passed in the SDK's form (`mcp__k9x_adapter_tools__<name>`); the SDK refuses to start a subagent whose names it does not recognize.

---

## Package invariants

Do not violate these without asking first.

1. **The adapter never accepts a pre-built `ClaudeAgentOptions`.** It constructs one, every call, from its own `_capabilities` registry. Accepting a pre-built options object (the way `CrewAIOrchestratorAdapter` accepts a pre-built `crew`) would mean trusting whatever tools/agents were already wired into it — exactly the encapsulation gap this package exists to close. This is the one place this package's design is deliberately *stricter* than the CrewAI adapter's, not just structurally different.
2. **Every subagent's `tools` list is validated against `_capabilities` at construction, and raises `ValueError` on any name outside it.** Never silently filter or narrow — a silent drop hides a caller's mistaken assumption about what authority they were granting.
3. **No subagent is enabled by default.** `subagents=` must be passed explicitly.
4. **Every tool call is decided by `_approve()`.** Never add a second path, a tool outside `_capabilities`, or an `allowed_tools` entry. A built-in tool a solution needs is registered as a capability with its own handler.
5. **`ClaudeAgentSDKOrchestratorAdapter.adapt_output()` stays a thin pass-through** (`{"messages": result}`). Full envelope normalization belongs in `ClaudeAgentSDKPayloadMapper.from_sdk_output()`, called exactly once, at the facade layer. `CrewAIOrchestratorAdapter.adapt_output()` duplicates its own mapper's normalization logic and — because the facade then normalizes a second time — silently produces a stringified-dict `output_text` on the second pass. Don't repeat that bug here.

---

## When the installed SDK differs from what this file assumes

The installed package wins. Re-verify the four "no inference seam" checks above and the subagent-routing claim (`grep -n "can_use_tool" .../claude_agent_sdk/_internal/query.py`) before trusting this file after any version bump. If a future SDK version *does* expose a genuine model-client injection point, that changes the conformance-tier decision itself — treat it as a reason to revisit this file's core claim, not a minor update.

## Documentation standards for this package

Same as Pet Store Agentic's: every capability claim here must correspond to either a passing test or a directly-verified source-level fact (cite the file/mechanism, as above). Do not claim this package achieves full governance parity with native K9-AIF agents — it doesn't, on the inference axis, permanently.
