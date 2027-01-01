# Capability index

Every ABB in `k9_aif_abb`, grouped by concern, with what ships out of the box
(OOB). **Read this before designing anything:** if a concern is listed, build
on its ABB or extend it; never add a parallel mechanism. Business decisions
(rules, limits, policies) are SBB content; the framework supplies the adapters
that evaluate them.

Kept honest by `k9_aif_abb/tests/test_capability_index.py`: it fails when a
`Base*` class in `k9_aif_abb` is missing here, or when this file names a
`Base*` class that no longer exists. Add the row in the same commit as the ABB.
Detail on each concern: `CLAUDE.md` (rules, gotchas) and `SKILLS.md` (recipes).

## Execution: Router → Orchestrator → Squad → Agent

| ABB | OOB | Built by / where |
|---|---|---|
| `BaseComponent` | (infra base: logging, monitor, bus) | `k9_core/base_component.py` |
| `BaseRouter` | `K9EventRouter` (1.38.0: `router.messaging: off` calls the routed orchestrator in-process, routes in `router.yaml`, no Kafka; `on`, the default, publishes as before; 1.39.0: topic from the route in `router.yaml`, then `routing.table`; a route with no topic or no bus refuses to start, k9_inspect K9-RTR-001), `RouterAgent` | `RouterFactory`; `BaseRouter.admit()` is the auth edge; `BaseRouter.deliver()`, `topic_for()`, `check_messaging()` |
| `BaseOrchestrator` | `IntentOrchestrator`, `GovernanceOrchestrator`, `DiagnosticOrchestrator`, the three framework adapters below | `OrchestrationFactory`, `OrchestratorRegistry` |
| `BaseHILOrchestrator` | used by `handle_requires_hil()`; 1.53.0: a flow resumes only on the decision recorded for its case, once (`hil_resume.py`), and replies can be signed (`hil_reply_signature.py`); 1.30.0: every request follows K9X HIL's task contract `k9x.hil.task/v1` (`build_hil_task_message`, `HILArtifact`) | publishes `hil.requests.<queue>`; see CLAUDE.md HIL |
| `BaseHILAdapter` | `OpenAIHILAdapter` (1.29.0: the OpenAI Agents SDK's `needs_approval` pause, routed through K9X HIL and resumed after the decision) | `k9_core/orchestration/base_hil_adapter.py`; paused runs in `PausedRunStore` (PostgreSQL schema or SQLite) |
| `BaseSquad` | `IntentSquad`; any squad YAML runs on `BaseSquad` (1.53.0, `step_controls.py`: an agent's `requires_hil` is a hold, `review_answer: required`, `approved_by: <rules step>`, each agent gets its own copy of the results) | `SquadLoader.from_agents()` |
| `BaseAgent` | `K9ContextSynthesizerAgent`, `EnrichmentAgent`, `K9RetrievalAgent`, `K9EmbeddingAgent`, `K9DocPreprocessor`, `DoclingParser` (1.37.0: `pipeline: vlm`), `AsyncAgent`, `ChatAgentABB`, `EncryptionAgent`, `AuthAgent`, `SecretManagerAgent`, `MessageAgent`, `ProcessorAgent`, `K9OpenAIAgent` (1.28.0: one OpenAI agent as a squad step; the squad sets the order) | `AgentLoader` (`class:` + `module:` in agent YAML), `AgentRegistry` |
| `BaseValidationLoopAgent` | `K9ValidationLoopAgent`, `K9PlanningLoopAgent` | SKILLS.md Skill 10 |
| `BaseCriticActorAgent` | `K9CriticActorAgent` | |
| `BaseIntentAgent` | `K9IntentAgent` | unknown `event_type` → `intent.in` |
| `BaseRulesAgent` | `K9RulesAgent` (rule → `hil` raises `RequiresHIL`; 1.35.0: on resume returns the person's decision; 1.53.0: no decision is a hold, `approves:` names the transaction an approval covers) | evaluates through a `BaseRulesAdapter` |
| `BaseFormatterAgent` | `WebFormatterAgent` | |
| `BaseMCPAgent` | `WebSearchAgent`; `MCPClientAgent` is a stub | |
| `BaseIoTAgent` | `MQTTAgent` | |
| `BaseSecurityAgent` | (contract only) | |
| `BaseMessageAgent` | `QueueMessageAgent`, `TopicMessageAgent` | |
| `BaseLoggingAgent` | `ConsoleLoggingAgent`, `FileLoggingAgent`, `CloudLoggingAgent`, `LoggingAgent` | |
| `BaseAdapter` | (root of the agent-framework adapters; an application extends `BaseAgentAdapter`) | `k9_core/base_adapter.py` |
| `BaseAgentAdapter` (extends `BaseOrchestrator` and `BaseAdapter`; unreleased: one governed flow for every agent framework; `run_agent()` starts only inside it; every tool call asks `approve_tool_call()`; each adapter states its `coverage`) | `CrewAIOrchestratorAdapter`, `LangGraphOrchestratorAdapter`, `ClaudeAgentSDKOrchestratorAdapter` (unreleased: no tool runs without K9-AIF's approval, Claude's built-in tools off), `OpenAIAgentsOrchestratorAdapter` (1.27.0: agents from agent YAML, K9 Model Router as the SDK model provider; a handoff group, where the model picks the next agent; 1.33.0: `agent_tools:`, a manager agent calling specialists as tools, OpenAI's Manager pattern; 1.35.0: the developer's own SDK agent guardrails, a tripwire mapped to a block or `RequiresHIL`; SDK coverage table in its CLAUDE.md), `PerplexityAgentOrchestratorAdapter` (unreleased, not yet run against the live API: K9 runs the tool loop, so every tool call and result is checked; the K9 Model Router picks among the models Perplexity serves; hosted tools refused, web search through `perplexity_search_capability()`) | `k9_core/orchestration/base_agent_adapter.py`; runs an existing crew, graph or SDK agent in the place of an Orchestrator; prove a new one with the contract tests in `tests/agent_adapter_contract.py`; SKILLS.md Skill 16 |

## Inference

| ABB | OOB | Built by / where |
|---|---|---|
| `BaseLLM` | `OllamaLLM`, `OpenAILLM`, `AzureOpenAILLM`, `WatsonxLLM`, `K9XLiteLLMBridgeAdapter`, `MockLLM` (1.37.0: `supports_images`; OpenAI, Ollama and Mock take page images; 1.41.0: replies are `LLMText`, a `str` with the server's token counts and finish reason) | `LLMFactory`; agents call only `llm_invoke()` |
| `BaseProviderAdapter` | Ollama, OpenAI, Azure OpenAI, watsonx, Mock | `ProviderAdapterRegistry` |
| `BaseModelRouter` | `K9ModelRouter` (learned routing, eligibility first; 1.37.0: a request with images needs a `vision` model; 1.41.0: the decision, token usage and catalog-priced cost on every model-call trace event), `DefaultModelRouter` | `ModelRouterFactory` (1.53.0: an application's own router by `class:` + `module:` or `register()`) |
| `BaseExternalModelRouter` | (SBB implements `select()`; 1.53.0: a routing service picks among the models K9 allows; K9 checks the pick and makes the call; service down, slow or wrong: K9's rules decide) | `ModelRouterFactory`; `inference.router.service`; exercise in SKILLS.md Skill 3 |
| `BaseEmbeddingService` | `OllamaEmbeddingService` | `EmbeddingServiceFactory` |
| `BasePromptEvaluator` | `K9PromptEvaluator` | `EvaluationFactory` |

## Governance and security

| ABB | OOB | Built by / where |
|---|---|---|
| `BaseGovernance` | `ShieldGovernance` (via `governance_from_config`), `GuardianGovernance` (1.50.0, opt-in `reexamine`: a quick "yes" gets a second look with the model's reasoning; overruled goes to a person or, `on_overruled: evidence`, to the application's rules, never passed; 1.48.0: `num_ctx`, its context window; 1.47.0: the model's native format, kept in `guardian_model.py` only, with fixed cases to run before a model switch), `VisionGovernance` (1.46.0, opt-in: reads the words in an image for Shield and Guardian to check), `ChainedGovernance`, `GovernanceAgent` | `GovernanceFactory`; every agent governed by construction |
| `BaseVulnerabilityCheck` | 18 Shield checks (list in CLAUDE.md; 1.51.0: three phrase checks read 27 more of K9X Satan's break-set attacks, 0 honest documents stopped; 1.49.0: `SecretRequestCheck`, and `PaymentDiversionCheck` reads bank-payment fraud letters; 1.45.0: a check may answer REVIEW, and `ShieldGovernance` raises `RequiresHIL`; 1.44.0: `AgentSteeringCheck`; 1.43.0: `RuntimeDetailRequestCheck`, and phrase checks read through disguised text, `payload_text.views()`) | `VulnerabilityChain`, built by `ShieldCheckFactory` (1.52.0: the framework's checks listed in `vulnerability/checks.yaml`, an application's own by `class:` + `module:` in its config or `register()`, `security.shield.file`, named chains `security.shield.chains`); catalog `k9_security/capabilities.yaml` |
| `BaseAttack` | (SATAN attacks live in `k9x_satan`) | `k9_security/attacks/`; one attack per check |
| `BaseZeroTrustGuard` | `DefaultZeroTrustGuard` | `BaseOrchestrator.apply_zero_trust()`; off unless `enable_zero_trust` |
| `BaseAuthorizationGuard` | `RoleBasedAuthorizationGuard` (action → roles) | |
| `BaseCompromiseGuard` | `PromptInjectionGuard` (weak substring match) | |
| `BaseDataLossGuard` | `SensitiveDataLossGuard` | |
| `BaseRiskEvaluator` | `ContextualRiskEvaluator` | |
| `BasePolicyEnforcer` | `RuntimePolicyEnforcer` | |
| `BaseAuthenticator` | `ApiKeyAuthenticator`, `OIDCAuthenticator` (`KeycloakAuthenticator`, `EntraIDAuthenticator`, `OktaAuthenticator`), `ChainedAuthenticator` | `AuthenticatorFactory`; `principal_type: agent` supported |
| `BaseIdentityResolver` | `PayloadIdentityResolver` (1.x default), `SignedIdentityResolver` | `security.identity.mode` |
| `BaseCredentialBroker` | `TokenExchangeCredentialBroker` (1.36.0: OAuth token exchange, RFC 8693; a connector with `on_behalf_of: {audience}` reaches its server with a token naming the verified caller; the caller's token kept server side by `admit()`, never in a payload) | `CredentialBrokerFactory` (`security.on_behalf_of`, opt-in, needs signed identity); `k9_core/identity/` |
| `BaseSecretManager` | `EnvSecretAdapter`, `VaultSecretAdapter` (HashiCorp Vault KV v2), `AwsSecretAdapter`, `IbmSecretAdapter` (IBM Secrets Manager) | `SecretManagerFactory`, `SecurityFactory` |
| (functions) | `require_approved()`, `requires_approval` (1.53.0: only the approved transaction runs, once) | `k9_core/governance/approval.py` |
| (functions) | `@govern_tool_call`, `screen_tool_call`, `@govern_tool_result`, `screen_tool_result` | `k9_security/tool_result_guard.py` |

## Tool gate (1.25.0, opt-in: `security.tool_gate.enabled`)

| ABB | OOB | Built by / where |
|---|---|---|
| `BaseToolDispatcher` | the dispatcher itself; `ToolCallPendingReview` (a `RequiresHIL`), `ToolCallDenied` | `BaseToolDispatcher.from_config()`; built per agent by the `BaseAgent` wrapper, per orchestrator by `resume_tool_call()`; `k9_core/tools/` |
| `BaseToolCallAuditLog` | `SQLiteToolCallAuditLog` (default `./runtime/tool_calls.db`), `InMemoryToolCallAuditLog` | `security.tool_gate.audit` |
| (value types) | `ToolCall`, `ToolRegistry`, `ToolSpec`, `RecordCheck`, `ToolCallDecision` | `security.tool_gate.tools` |

## K9X Filters (1.32.0, opt-in: `filters.enabled`)

Governance decides; filters transform. In filters run on an agent's payload before governance pre, out
filters on its output before governance post (the `BaseAgent` wrapper, so every agent class gets them).

| ABB | OOB | Built by / where |
|---|---|---|
| `BaseFilter` | `K9TextNormalizeFilter` (in: NFKC, invisible and tag characters), `K9AttentionFilter` (in: quarantine, score, de-duplicate, prune to a budget, label trust), `K9JsonOutputFilter` (out: validated JSON or a failure), `K9ProvenanceFilter` (in + out: `sources` from k9x Origin answers) | `FilterFactory` (OOB names, `register()`, `class:` + `module:`); contract `k9_core/filters/`, OOB `k9_filters/`; design `docs/design/k9x-filters-design.md` |

## Integration and tools

| ABB | OOB | Built by / where |
|---|---|---|
| `BaseIntegrationAdapter` | (root of the adapter family) | `IntegrationAdapterFactory` |
| `BaseRulesAdapter` | `K9RulesAdapter` (YAML rules), `RestRulesAdapter` (decision service: ODM, Drools, ...), `GoRulesAdapter` (1.29.0: GoRules agent; the K9X Rules Engine) | rules themselves are SBB content |
| `BaseApiAdapter` | `HttpApiAdapter` | |
| `BaseDataAdapter` | `SqlDataAdapter` | |
| `BaseMessagingAdapter` | (contract only) | |
| `BaseBpmAdapter` | (contract only) | |
| `BaseWorkflowAdapter` | (contract only) | |
| `BaseProcessFlowAdapter` | (contract only) | |
| `BaseConnector` | `MCPStreamableHttpConnector`, `MCPHttpConnector` (REST only), `MCPStdioConnector`, `MCPClientConnector` | `MCPClientConnectionFactory`, `ConnectorFactory` |
| `BaseMCPServer` | `ContextMCPServer`, `MCPInferenceServer`; `OriginMCPServer` | `k9_mcp/servers/` |

## Context, streams and k9x Origin

| ABB | OOB | Built by / where |
|---|---|---|
| `BaseEventFabric` | `KafkaEventFabric`, `InMemoryEventFabric` | `StreamsFactory` (refuses ungoverned streams in production) |
| `BaseEnvelopeMapper` | `AutoEnvelopeMapper`, `DebeziumEnvelopeMapper`, `LogLineEnvelopeMapper`, `NativeEnvelopeMapper` | `streams.mappers` |
| `BaseContextProjection` | (SBB implements) | |
| `BaseContextState` | `InMemoryContextState`, `RedisContextState` | |
| `BaseContextStream` | (contract only) | |
| `BaseContextWindow` | `InMemoryContextWindow` | |
| `BaseStreamProvider` | `RedpandaStreamProvider` | `StreamingFactory` |
| `BaseOrigin` | `K9Origin` (facts with provenance; no business decisions) | `OriginFactory`; `config/origin.yaml` |
| `BaseConflictRule` | `LateEventRule`, `TransitionRule` | |

## Retrieval and data

| ABB | OOB | Built by / where |
|---|---|---|
| `BaseRetriever` | `K9Retriever` | `RetrieverFactory` |
| `BaseDocParser` | (SBB implements; `DoclingParser` is an agent) | |
| `BaseVectorDB` | `ChromaDBAdapter`, `MilvusAdapter`, `PgVectorAdapter`, `QdrantAdapter` | |

## Persistence, storage, cache, sessions, messaging

| ABB | OOB | Built by / where |
|---|---|---|
| `BasePersistence` | `MemoryPersistence`, `SQLitePersistence` | `PersistenceFactory` |
| `BaseDatabaseStorage` | `PostgresDatabaseStorage`, SQLite | `RoutingStateStore` (holds `hil_pending`) |
| `BaseStorage` | `LocalFileStorage` | |
| `BaseObjectStorage` | `S3ObjectStorageAdapter`, `IbmCosObjectStorageAdapter`, `LocalObjectStorageAdapter` | `ObjectStorageFactory`; large events travel as links |
| `BaseCache` | `InMemoryAdapter`, `RedisAdapter` | `CacheFactory` |
| `BaseSessionStore` | `InMemorySessionStore`, `SQLiteSessionStore`, `RedisSessionStore` | `SessionFactory`, `SessionRegistry` |
| `BaseQueue` | `LocalQueue` | `MessageFactory`; Kafka via `K9EventBus` (Router/Orchestrator only) |

## Observability, presentation, inspection

| ABB | OOB | Built by / where |
|---|---|---|
| `BaseMonitor` | `ConsoleMonitor`, `PrometheusMonitor`, `OTelMonitor`, `CloudWatchMonitor`, `MonitorServer` | `MonitorFactory` |
| (functions) | the trace bus: `emit_trace_event`, `trace_scope`, `register_trace_callback` (one default callback), `add_trace_sink` / `remove_trace_sink` (1.40.0: any number of sinks; Lifecycle, HIL and, 1.50.0, `ToolCall` events reach sinks only; 1.51.0: Decision events, and `stopped_by` on a stopped request's Lifecycle errors) | `k9_utils/trace_events.py`; CLAUDE.md "Trace events" |
| `BaseSignalSink` | `JsonlSignalSink`, `KafkaSignalSink` (topic `k9x.signals.<app>`, via `K9EventBus`), `OTelSignalSink` (spans, OTel GenAI attributes on model calls) (1.40.0, K9X Signals: every trace event recorded; bounded queue, never slows the request; 1.42.0: `project`, `team`, `env` labels on every event) | `SignalSinkFactory` (`signals:` config; the Router and Orchestrators attach it); contract `k9_core/signals/`, OOB `k9_signals/` |
| `BaseUI` | `ConsoleUI`, `WebUI` | |
| `BaseInspectionRule` | K9-DEC-001/002, K9-KAF-001, `DirectModelAccessRule`, `EgressCoverageRule`, `AgentContractRule`, ... | `InspectionRuleRegistry`; `k9aif inspect` |
