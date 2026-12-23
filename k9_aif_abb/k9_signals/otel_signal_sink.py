# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""OTelSignalSink: trace events as OpenTelemetry spans, so a K9-AIF request opens in any OTel tool.

Config::

    signals:
      sink: otel
      otel:
        exporter: otlp_http            # otlp_http (default) | otlp_grpc | console
        endpoint: ...                  # default: $OTEL_EXPORTER_OTLP_ENDPOINT, then the exporter's own default

Mapping:

- ``Lifecycle`` start/end becomes one span, ``"<level> <name>"`` (``router``, ``orchestrator``,
  ``squad``, ``agent``), nested as the run nested; an error ends it with status ERROR and
  ``k9.kind`` (``failure``, ``blocked``, ``hil``).
- ``LLMCall`` becomes a child span ``"chat <model>"`` with the OpenTelemetry GenAI attributes
  (``gen_ai.request.model``, ``gen_ai.system``, ``gen_ai.usage.input_tokens`` /
  ``output_tokens``, 1.41.0: ``gen_ai.response.finish_reasons``), timed by ``latency_ms``.
- Every other event (``ShieldChain``, ``ZeroTrust``, ``HIL``, ...) becomes a span event on the
  innermost open span of its request, or a zero-length span when none is open.
- Every span carries ``k9.trace_id`` (the framework's id) and the service name is the application; 1.42.0: the
  application's ``project`` is ``service.namespace``, ``env`` is ``deployment.environment.name``, ``team`` is
  ``k9.team``.

The sink uses its own ``TracerProvider``, so an application's global OpenTelemetry setup is left as
it is. Spans of a request whose end never arrives (a crashed process) are ended as unfinished when
more than ``max_open_traces`` requests are open (default 10000).
"""

from __future__ import annotations

import os
from collections import OrderedDict
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from k9_aif_abb.k9_core.signals.base_signal_sink import BaseSignalSink


def _ns(ts: Optional[str]) -> Optional[int]:
    if not ts:
        return None
    try:
        return int(datetime.fromisoformat(ts).timestamp() * 1_000_000_000)
    except (TypeError, ValueError):
        return None


def _attrs(event: Dict[str, Any], skip=("type",)) -> Dict[str, Any]:
    """Event fields as OTel attributes (scalars and lists of scalars; anything else as text)."""
    out = {}
    for key, value in event.items():
        if key in skip or value is None:
            continue
        if isinstance(value, (str, bool, int, float)):
            out[f"k9.{key}"] = value
        elif isinstance(value, list) and all(isinstance(v, (str, bool, int, float)) for v in value):
            out[f"k9.{key}"] = list(value)
        else:
            out[f"k9.{key}"] = str(value)
    return out


def _exporter(opts: Dict[str, Any]):
    kind = str(opts.get("exporter", "otlp_http")).lower()
    endpoint = opts.get("endpoint") or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    if kind == "console":
        from opentelemetry.sdk.trace.export import ConsoleSpanExporter
        return ConsoleSpanExporter()
    if kind == "otlp_http":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        if endpoint and not endpoint.rstrip("/").endswith("/v1/traces"):
            endpoint = endpoint.rstrip("/") + "/v1/traces"
        return OTLPSpanExporter(endpoint=endpoint) if endpoint else OTLPSpanExporter()
    if kind == "otlp_grpc":
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        return OTLPSpanExporter(endpoint=endpoint) if endpoint else OTLPSpanExporter()
    raise ValueError(f"signals.otel.exporter must be otlp_http, otlp_grpc or console, got {kind!r}")


class OTelSignalSink(BaseSignalSink):
    name = "otel"

    def __init__(self, config=None, *, app=None, root_config=None, exporter=None):
        """``exporter``: an OTel ``SpanExporter`` to use instead of the configured one (tests use
        ``InMemorySpanExporter``)."""
        from opentelemetry import trace
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

        opts = dict((config or {}).get("otel") or {})
        self._trace_api = trace
        # 1.42.0: the application's labels as the standard resource attributes (service.namespace is the group a
        # service belongs to; deployment.environment.name its environment), team as k9.team.
        attrs = {"service.name": app or "k9-aif-app"}
        cfg = config or {}
        for key, attr in (("project", "service.namespace"), ("env", "deployment.environment.name"),
                          ("team", "k9.team")):
            if cfg.get(key) not in (None, ""):
                attrs[attr] = str(cfg[key])
        self.provider = TracerProvider(resource=Resource.create(attrs))
        if exporter is not None:
            self.provider.add_span_processor(SimpleSpanProcessor(exporter))
        else:
            self.provider.add_span_processor(BatchSpanProcessor(_exporter(opts)))
        self.tracer = self.provider.get_tracer("k9_aif_abb.k9_signals")
        self.max_open_traces = int(opts.get("max_open_traces", 10000))
        # k9 trace id -> stack of (level, name, span); only the worker thread touches it
        self._open: "OrderedDict[str, List[Tuple[str, str, Any]]]" = OrderedDict()
        super().__init__(config, app=app, root_config=root_config)

    # ── events → spans ─────────────────────────────────────────────────────
    def write(self, event: Dict[str, Any]) -> None:
        kind = event.get("type")
        tid = str(event.get("trace_id") or "")
        if kind == "Lifecycle":
            self._lifecycle(tid, event)
        elif kind == "LLMCall":
            self._llm_call(tid, event)
        else:
            self._point(tid, event)

    def _parent(self, tid: str):
        stack = self._open.get(tid)
        if stack:
            return self._trace_api.set_span_in_context(stack[-1][2])
        return None

    def _lifecycle(self, tid: str, event: Dict[str, Any]) -> None:
        level, name, phase = event.get("level"), event.get("name"), event.get("phase")
        ts = _ns(event.get("ts"))
        if phase == "start":
            span = self.tracer.start_span(f"{level} {name}", context=self._parent(tid), start_time=ts,
                                          attributes=_attrs(event, skip=("type", "phase")))
            self._open.setdefault(tid, []).append((level, name, span))
            self._open.move_to_end(tid)
            self._evict()
            return
        stack = self._open.get(tid) or []
        for i in range(len(stack) - 1, -1, -1):
            if stack[i][0] == level and stack[i][1] == name:
                _, _, span = stack.pop(i)
                break
        else:
            self.logger.debug("[otel] %s %s %s without a start; not exported", level, name, phase)
            return
        if phase == "error":
            from opentelemetry.trace import Status, StatusCode
            span.set_status(Status(StatusCode.ERROR, f"{event.get('error_type')}: {event.get('error')}"))
            for key in ("kind", "error_type", "error"):
                if event.get(key) is not None:
                    span.set_attribute(f"k9.{key}", event[key])
        if event.get("duration_ms") is not None:
            span.set_attribute("k9.duration_ms", event["duration_ms"])
        span.end(end_time=ts)
        if not stack:
            self._open.pop(tid, None)

    def _llm_call(self, tid: str, event: Dict[str, Any]) -> None:
        end = _ns(event.get("ts"))
        latency = event.get("latency_ms")
        start = end - int(latency * 1_000_000) if end and isinstance(latency, (int, float)) else end
        model = event.get("model") or event.get("model_alias") or "model"
        attrs = _attrs(event)
        attrs["gen_ai.operation.name"] = "chat"
        attrs["gen_ai.request.model"] = model
        if event.get("provider"):
            attrs["gen_ai.system"] = event["provider"]
        if isinstance(event.get("tokens_in"), int):
            attrs["gen_ai.usage.input_tokens"] = event["tokens_in"]
        if isinstance(event.get("tokens_out"), int):
            attrs["gen_ai.usage.output_tokens"] = event["tokens_out"]
        if event.get("finish_reason"):                       # 1.41.0
            attrs["gen_ai.response.finish_reasons"] = [str(event["finish_reason"])]
        span = self.tracer.start_span(f"chat {model}", context=self._parent(tid), start_time=start,
                                      attributes=attrs)
        span.end(end_time=end)

    def _point(self, tid: str, event: Dict[str, Any]) -> None:
        stack = self._open.get(tid)
        attrs = _attrs(event)
        if stack:
            stack[-1][2].add_event(str(event.get("type")), attributes=attrs, timestamp=_ns(event.get("ts")))
            return
        ts = _ns(event.get("ts"))
        span = self.tracer.start_span(str(event.get("type")), start_time=ts, attributes=attrs)
        span.end(end_time=ts)

    def _evict(self) -> None:
        while len(self._open) > self.max_open_traces:
            tid, stack = self._open.popitem(last=False)
            for _, _, span in reversed(stack):
                span.set_attribute("k9.unfinished", True)
                span.end()
            self.logger.warning("[otel] trace %s had no end within %d open requests; its spans were ended "
                                "as unfinished", tid, self.max_open_traces)

    def on_close(self) -> None:
        for stack in self._open.values():
            for _, _, span in reversed(stack):
                span.set_attribute("k9.unfinished", True)
                span.end()
        self._open.clear()
        self.provider.shutdown()
