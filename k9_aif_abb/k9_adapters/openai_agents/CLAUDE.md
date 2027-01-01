# CLAUDE.md — OpenAI Agents SDK Adapter (Package Level)

Framework conventions live in the root `CLAUDE.md`; this file covers what is specific to this
package. Diagrams: `docs/block_diagram.puml` (where the adapter sits), `docs/class_diagram.puml`.

## What this package is

An OOB orchestrator adapter (1.27.0) that runs OpenAI Agents SDK agents under K9-AIF governance.
Same three-part shape as `crewai/`, `langgraph/`, `claude_agent_sdk/`: facade
(`K9OpenAIAgentsAdapter`), orchestrator adapter (`OpenAIAgentsOrchestratorAdapter`), payload
mapper. The adapter is an orchestrator: the Router sends it an `event_type`; the SDK's Runner and
its agents take the place of Squad -> Agent on that path.

## Three ways to run several agents (1.28.0; Manager 1.33.0)

OpenAI's names: orchestrating via code (the squad), Decentralized (handoffs), Manager (agents as tools).

| | `K9OpenAIAgent` in a squad (recommended) | `OpenAIAgentsOrchestratorAdapter` handoffs |
|---|---|---|
| Who picks the next agent | The squad's `flow:` (the architecture) | The model, from `transfer_to_<agent>` tools |
| Same input, same path | Yes | Not guaranteed |
| Synthesis | The squad's `synthesis:` (`K9ContextSynthesizerAgent`) | None |
| Zero Trust | On the orchestrator that runs the squad | Also per agent turn (`openai_agent:<name>`) and per tool call (`agent_tool:<name>`) |
| Tools, model | Same `build_function_tool` guardrails, same `K9ModelProvider` | Same |

**Manager (`agent_tools:`, 1.33.0)**, also in `OpenAIAgentsOrchestratorAdapter`: the manager's model calls
specialists as tools (`Agent.as_tool`, tool name `spanish_agent` for `SpanishAgent`), gets each answer back
and writes the one reply. Each delegation carries the same K9 tool guardrails (`_k9_tool_guardrails`: Shield on
the input the manager sends and on the answer returned). The specialist's nested `Runner.run` gets
`_CurrentRunHooks`, which forwards to the run's `_K9RunHooks` through a contextvar (the tool is built once,
hooks per run with the caller's identity); with no run in progress it raises `PermissionError`, never runs
unchecked. `failure_error_function=None` plus `_record_tool_error` keep error types. Construction: unknown
names, self, missing `description`, loops, capability-name clashes and more than `max_agent_tools` (5) raise.
Tests: the "Manager pattern" section of `tests/test_openai_agents_adapter.py`.

`K9OpenAIAgent` (`k9_openai_agent.py`): one OpenAI agent, built from its agent YAML, run as one governed
squad step through `Runner.run` with no handoffs (`handoffs:` in its YAML is refused). The application
adds one small subclass per agent (`class WeatherAgent(K9OpenAIAgent): pass`) so `AgentLoader` and
`BaseSquad` find it by class name; tools come in as `SquadLoader` `agent_kwargs={"capabilities": [...]}`.
The step prompt is the request (`prompt`/`query`/`question`/`text`/`input`) plus `squad_digest`, or each
earlier step's `output`. Tests: `tests/test_openai_agent_squad.py` (no handoff offered to the model, flow
order, earlier results read, digest used, governance at each step, `RequiresHIL` keeps its type).

## Conformance tier: action and inference governed

Stronger than the Claude adapter (action only), because the OpenAI SDK has a model seam
(`RunConfig.model_provider`). With `model_routing: k9` (default) `K9ModelProvider` asks the router
through `llm_route()` for every model the SDK needs; eligibility applies (`tool_calling` is
required for agents with tools or handoffs, since a handoff is a function call; `confidential` for a
confidential request) and fails closed. The
SDK makes the call through `OpenAIChatCompletionsModel`, so only OpenAI-compatible backends
(`ollama`, `openai`) are served; any other backend raises `ValueError`.

## Where each check runs (all verified by `tests/test_openai_agents_adapter.py`)

| Point | Mechanism | Test |
|---|---|---|
| Before the run | `apply_zero_trust`, then `apply_pre_governance` | `test_injected_request_never_reaches_the_model` |
| Each agent's turn | `RunHooks.on_agent_start` -> Zero Trust, action `openai_agent:<name>` | `test_zero_trust_is_applied_to_each_agent` |
| Each tool call | tool input guardrail -> `approve_tool_call()` (Zero Trust `agent_tool:<name>`, then governance at both stages); refusal = `reject_content` | `test_refused_tool_call_does_not_run_the_tool` |
| Each tool result | tool output guardrail -> `screen_tool_result`; refusal = withheld notice | `test_poisoned_tool_result_is_withheld_from_the_model` |
| Each model reply | `RunHooks.on_llm_end` -> `apply_post_governance`; a block ends the run | `test_blocked_model_reply_ends_the_run` |
| Final output | `apply_post_governance` | `test_clean_run_checks_every_step` |

No separate per-agent input check: everything entering an agent's context was checked where it
entered (request, tool result, previous agent's reply). Re-screening the history would repeat
text, which `SemanticDriftCheck` flags (see `k9_security/CLAUDE.md`).

## Verified facts (openai-agents 0.24.0; re-verify after a bump)

- Tool guardrails run only for `FunctionTool`; hosted tools and handoffs never pass them (SDK docs,
  guardrails page). The adapter builds every tool from `ToolCapability`, so hosted tools can't be given.
- Agent-level SDK guardrails run only on the first agent's input and the last agent's output. K9's own
  checks therefore use the hooks, which cover every agent. The developer's own agent guardrails are
  supported since 1.35.0 (below), beside K9's checks.
- An exception raised in a `RunHooks` method propagates out of `Runner.run()` (reply-block test).
- The SDK re-raises a tool handler's exception wrapped in `UserError`. The adapter records the original
  in `_TOOL_ERRORS` and raises it, so `RequiresHIL` / `PermissionError` keep their type
  (`test_review_raised_inside_a_tool_keeps_its_type`). Without
  `set_function_tool_failure_error_function(tool, None)` the SDK would instead turn the error into text
  for the model.
- Tracing exports to OpenAI by default; the adapter sets `tracing_disabled=True` unless
  `openai_agents.export_traces: true`.
- `openai-agents` needs `openai>=3`; `crewai` (through `instructor`) needs `openai<3`. Separate
  environments; `openai-agents` is not in the `all` extra.

## Agent guardrails (1.35.0): the developer's own, mapped into K9-AIF

`openai_guardrails.py`. Agent YAML lists SDK guardrails by `function` + `module` (decorated
`@input_guardrail` / `@output_guardrail`, or a plain function, which is wrapped):

```yaml
input_guardrails:
  - {function: churn_detection_tripwire, module: support.guardrails, on_trip: hil, hil_queue: retention}
output_guardrails:
  - {function: no_refund_promises, module: support.guardrails}
```

| Tripwire | K9-AIF signal | Then |
|---|---|---|
| `on_trip: block` (default) | `PermissionError` | Recorded like a k9x Shield block |
| `on_trip: hil` (input only) | `RequiresHIL` (`task_type: guardrail-review`, `resume_state: {guardrail: {<owner>: <name>}}`) | Approved: the run starts again without that guardrail. Rejected: `PermissionError` |

- Both paths: `K9OpenAIAgent` (a squad step is its own run, so its guardrails run on every step) and
  `OpenAIAgentsOrchestratorAdapter`.
- Refused at construction: an input guardrail on an agent the SDK would never run it for (not the entry
  agent and not used as a tool); `on_trip: hil` on an output guardrail (a rerun writes a different answer
  from the one reviewed) or, in the orchestrator adapter, on any agent but the entry agent; a wrong kind,
  a missing module or function, an unknown `on_trip`, a name used twice.
- They add to K9's checks, never replace them. Tests: `tests/test_openai_guardrails.py`.
- A guardrail that runs an agent of its own (the guide's churn check) passes
  `run_config=current_run_config()` to its `Runner.run`: the check's model call is then routed by the K9 Model
  Router on the run's provider. Without it the nested run uses the SDK's default provider (OpenAI, ungoverned),
  and a client created at import fails on the next step's event loop ("Event loop is closed", seen on Ollama).
  Outside a run `current_run_config()` raises.

## OpenAI Agents SDK coverage (openai-agents 0.24.0)

What the adapter does with each SDK feature. "Refused" is deliberate: the feature would bypass a K9 check.

| SDK feature | Status | How |
|---|---|---|
| `name`, `instructions`, `handoff_description` | Supported | Agent YAML `name`, `role`/`goal`/`instructions`, `description` |
| `model`, `model_settings` | Mapped | `model` = K9 catalog alias, the K9 Model Router picks (`K9ModelProvider`); `temperature`, `max_tokens` |
| Function tools | Mapped | Built only from registered `ToolCapability`; each carries K9 tool guardrails (Shield on call and result) |
| Hosted tools (web search, file search, computer use, code interpreter) | Refused | They never pass tool guardrails, so they would run unchecked |
| `mcp_servers` | Not supported | Their tools would bypass the K9 tool guardrails; wrap an MCP tool as a `ToolCapability` over a K9 MCP connector |
| `handoffs` | Supported | Orchestrator adapter, capped by `max_handoffs`; Zero Trust per agent turn. Refused in a squad step (the flow decides) |
| `Agent.as_tool` (Manager) | Supported | `agent_tools:` (1.33.0), capped by `max_agent_tools` |
| `output_type` | Supported | `structured_output:` (squad step) |
| `input_guardrails`, `output_guardrails` | Mapped (1.35.0) | `PermissionError` or `RequiresHIL`, above |
| `needs_approval` | Mapped (1.29.0) | K9X HIL through `OpenAIHILAdapter`; squad step |
| `RunHooks` | Used by K9 | `_K9RunHooks`: Zero Trust per turn, egress check per reply; not open to the application |
| Agent `hooks`, `tool_use_behavior`, `reset_tool_choice` | Not exposed | SDK defaults |
| `prompt` (stored prompts), `previous_response_id`, `conversation_id` | Not supported | Server-side state on OpenAI's Responses API; the adapter uses Chat Completions models |
| `session` (SDK memory) | Not supported | K9-AIF sessions (`session.enabled`) belong to the orchestrator |
| `Runner.run_streamed` | Not wrapped | Open |
| Tracing | Mapped | Off by default (`openai_agents.export_traces`); K9 trace events from hooks and guardrails |
| `RunConfig` guardrails, `handoff_input_filter`, history mappers, `sandbox`, `tool_execution` | Not exposed | SDK defaults |

## Shield notes for solutions using this adapter

- `ToolArgumentCheck` reads tool arguments, not reply text. Listed under ingress or egress, it sees every tool call
  (`approve_tool_call()` runs both stages).
- `PIIBoundaryCheck` matches US ZIP codes and flags (doesn't block) by default. Leave
  `block_on_match` off for any solution whose input is a ZIP code.

## Invariants

1. Never accept a pre-built `Agent`, tool or `RunConfig` from a caller. (Guardrails are loaded by
   `module` + `function` like agent classes; they only add checks, so they don't weaken this.)
2. Every tool and handoff name in a spec is validated at construction (`ValueError`), never filtered.
3. The handoff group stays capped (`max_handoffs`), and so does a manager's team (`max_agent_tools`); a known multi-step process is a K9 squad of `K9OpenAIAgent` steps (1.28.0).
4. `adapt_input` / `adapt_output` stay thin; the mapper normalizes once, at the facade.
5. Router access only through `llm_route()`; this package never imports `ModelRouterFactory`.

## Open

- Tool gate: the run executes in a gate session, so connector calls inside a handler are proposed
  to the dispatcher, and a review is raised with its type. (The SDK's own approval pause is a separate,
  built path: `needs_approval` + `OpenAIHILAdapter`, below.)

## Human in the loop (1.29.0)

A tool listed under `needs_approval:` in a `K9OpenAIAgent`'s YAML pauses the OpenAI run. `OpenAIHILAdapter`
(`BaseHILAdapter`) saves the SDK's run state in `PausedRunStore` and the agent raises `RequiresHIL` (reviewer
`context`: agent, request, tool calls with arguments; `resume_state`: only the store key). The orchestrator
publishes it; on the reply the Router resumes; the squad skips the steps already done; the agent restores the
`RunState`, approves or rejects every waiting call, and continues the same run. Approved = K9X HIL `action:
complete`. Tests: `tests/test_openai_agent_hil.py`. Applies to `K9OpenAIAgent` (squad steps), not to the handoff
adapter.
- `K9TraceProcessor` (SDK spans -> K9 trace events) is not built; the hooks emit K9 events for agent
  turns, handoffs, model replies and calls, and the tool guardrails for tool calls and results.
- Streaming (`Runner.run_streamed`) is not wrapped.
