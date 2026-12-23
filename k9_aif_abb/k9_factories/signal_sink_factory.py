# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
SignalSinkFactory: the process's K9X Signals sink (1.40.0, opt-in).

Configured from ``signals:`` by ``BaseRouter`` and ``BaseOrchestrator`` when they are built, so an
application turns Signals on in config alone, with no code. One configuration per process; a
different one raises ``ConfigConflictError``. A process with neither (a script running squads) calls
``SignalSinkFactory.configure(config)`` itself.

Config::

    signals:
      enabled: true
      app: my-app               # names the application on every event; or $K9_APP_NAME. Required.
      project: my-project       # 1.42.0, optional: labels on every event (LABEL_KEYS), values set by the
      team: my-team             #   application; a store groups by project and filters by env. The OTel
      env: prod                 #   sink maps them to service.namespace and deployment.environment.name.
      sink: kafka               # kafka | otel | jsonl | a registered name | {class: ..., module: ...}
      capture: metadata         # 1.40.0: metadata only (no content kept)
      queue_size: 10000         # events waiting to be written; beyond it they are dropped and counted
      kafka: {topic: k9x.signals.{app}}
      otel:  {exporter: otlp_http, endpoint: ...}
      jsonl: {path: ./runtime/signals/{app}.jsonl}

When enabled, the sink is attached to the trace bus as ``signals`` (``add_trace_sink``) and the
application's name is set on every event (``set_trace_app``). A sink that cannot be built (a broker
that cannot be reached in production, a missing OpenTelemetry package) raises, so the process does
not start believing it is recorded.
"""

from __future__ import annotations

import atexit
import importlib
import logging
import os
from threading import Lock
from typing import Any, Dict, Optional, Type

from k9_aif_abb.k9_core.signals.base_signal_sink import BaseSignalSink, capture_level
from k9_aif_abb.k9_factories.factory_errors import ConfigConflictError
from k9_aif_abb.k9_utils.config_flags import config_flag
from k9_aif_abb.k9_utils import trace_events

log = logging.getLogger("SignalSinkFactory")

SINK_NAME = "signals"
_OOB = {
    "jsonl": ("k9_aif_abb.k9_signals.jsonl_signal_sink", "JsonlSignalSink"),
    "kafka": ("k9_aif_abb.k9_signals.kafka_signal_sink", "KafkaSignalSink"),
    "otel": ("k9_aif_abb.k9_signals.otel_signal_sink", "OTelSignalSink"),
}


def signals_config(config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The ``signals:`` block when enabled, else {}."""
    block = (config or {}).get("signals") or {}
    return dict(block) if isinstance(block, dict) and config_flag(block.get("enabled"), False) else {}


class SignalSinkFactory:
    """Static factory: builds the configured ``BaseSignalSink`` and attaches it to the trace bus."""

    _registry: Dict[str, Type[BaseSignalSink]] = {}
    _lock = Lock()
    _config: Optional[Dict[str, Any]] = None
    _sink: Optional[BaseSignalSink] = None
    _atexit = False

    def __init__(self, *args, **kwargs):
        raise RuntimeError("SignalSinkFactory is static and cannot be instantiated")

    @staticmethod
    def register(name: str, cls: Type[BaseSignalSink], replace: bool = False) -> None:
        """A solution's own sink, selected with ``signals.sink: <name>``. An OOB or taken name is
        refused unless ``replace=True``."""
        key = name.lower()
        if not (isinstance(cls, type) and issubclass(cls, BaseSignalSink)):
            raise TypeError(f"{cls!r} is not a BaseSignalSink")
        with SignalSinkFactory._lock:
            if not replace and (key in _OOB or key in SignalSinkFactory._registry):
                raise ValueError(f"signal sink name {name!r} is taken; pass replace=True to replace it")
            SignalSinkFactory._registry[key] = cls

    @staticmethod
    def _class_for(spec: Any) -> Type[BaseSignalSink]:
        if isinstance(spec, dict):
            cls = getattr(importlib.import_module(str(spec["module"])), str(spec["class"]))
        else:
            key = str(spec or "").lower()
            if key in SignalSinkFactory._registry:
                return SignalSinkFactory._registry[key]
            if key not in _OOB:
                raise ValueError(f"signals.sink: unknown sink {spec!r} (OOB: {sorted(_OOB)}, or register() "
                                 "your own, or {class: ..., module: ...})")
            module, name = _OOB[key]
            cls = getattr(importlib.import_module(module), name)
        if not (isinstance(cls, type) and issubclass(cls, BaseSignalSink)):
            raise TypeError(f"signals.sink {spec!r} is not a BaseSignalSink")
        return cls

    @staticmethod
    def configure(config: Optional[Dict[str, Any]]) -> bool:
        """Build and attach the sink from ``signals:``. Returns whether Signals is on. Again with the
        same block is a no-op; a different one raises ``ConfigConflictError``."""
        cfg = signals_config(config)
        if not cfg:
            return False
        with SignalSinkFactory._lock:
            if SignalSinkFactory._config is not None:
                if SignalSinkFactory._config != cfg:
                    raise ConfigConflictError("signals: is already configured differently in this process "
                                              "(one application per process)")
                return True
            app = cfg.get("app") or os.environ.get("K9_APP_NAME")
            if not app:
                raise ValueError("signals.enabled needs signals.app (or $K9_APP_NAME): every event names "
                                 "its application, so one store can hold several")
            capture_level(cfg)                                     # refuse an unavailable level first
            if "sink" not in cfg:
                raise ValueError("signals.enabled needs signals.sink: kafka, otel, jsonl or your own")
            labels = {k: cfg.get(k) for k in trace_events.LABEL_KEYS if cfg.get(k) not in (None, "")}
            trace_events.set_trace_labels(labels)                  # refuse a bad label before building the sink
            try:
                cls = SignalSinkFactory._class_for(cfg["sink"])
                sink = cls(cfg, app=str(app), root_config=config)
            except Exception:
                trace_events.set_trace_labels(None)                # nothing attached: no labels left behind
                raise
            trace_events.set_trace_app(str(app))
            trace_events.add_trace_sink(sink, SINK_NAME)
            SignalSinkFactory._sink = sink
            SignalSinkFactory._config = cfg
            if not SignalSinkFactory._atexit:
                atexit.register(SignalSinkFactory.reset)           # write what is queued when the process ends
                SignalSinkFactory._atexit = True
        log.info("[Factory] K9X Signals on: app=%s sink=%s capture=%s labels=%s", app, sink.name, sink.capture,
                 trace_events.trace_labels() or "-")
        return True

    @staticmethod
    def enabled() -> bool:
        return SignalSinkFactory._config is not None

    @staticmethod
    def sink() -> Optional[BaseSignalSink]:
        """The attached sink, or None when Signals is off."""
        return SignalSinkFactory._sink

    @staticmethod
    def reset() -> None:
        """Detach and close the sink (tests, shutdown). Queued events are written first."""
        with SignalSinkFactory._lock:
            sink, SignalSinkFactory._sink = SignalSinkFactory._sink, None
            was_on = SignalSinkFactory._config is not None
            SignalSinkFactory._config = None
        if sink is not None:
            trace_events.remove_trace_sink(SINK_NAME)
            sink.close()
        if was_on:
            trace_events.set_trace_app(None)
            trace_events.set_trace_labels(None)
