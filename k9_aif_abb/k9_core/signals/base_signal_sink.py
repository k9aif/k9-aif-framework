# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
BaseSignalSink: where an application's trace events are recorded (K9X Signals, 1.40.0).

A monitor (``BaseMonitor``) records metrics; a signal sink records events: every trace event the
framework emits (``LLMCall``, ``ShieldChain``, ``Lifecycle``, ``HIL``, ...), one by one, so a request can
be rebuilt later. ``SignalSinkFactory`` builds the configured sink and attaches it to the trace bus
(``add_trace_sink``); a subclass implements only ``write()``.

What the base does for every sink:

- **Never slows the request.** ``__call__`` (the trace bus's entry) only puts the event on a bounded
  queue; one worker thread calls ``write()``. When the queue is full the event is dropped, counted
  (``stats()["dropped"]``) and logged, never silently lost and never waited for.
- **A failing write never breaks anything.** It is counted (``failed``) and logged; the next event is
  written as usual.
- **Capture level** (``signals.capture``). ``metadata`` (the default, the only level in 1.40.0): the
  event's fields minus content (``CONTENT_KEYS``: prompts, answers, payloads, comments) and minus free
  text (``TEXT_KEYS``: ``error``, ``message``, ``reason``), at any depth. Free text is written from the
  request: a Shield check's message quotes the text it matched, and an exception's message (an agent's
  ``Lifecycle`` error, a block) can quote the document. The structured fields stay: ``error_type``,
  ``blocked_by``, each check's name, status and severity, decisions, counts, durations.
  ``redacted`` and ``full`` (masked or complete content, design 8b) are refused until events carry
  content to keep.
- **JSON-safe.** Each event is converted to plain JSON types (anything else as ``str``) before
  ``write()``, so a sink can serialise it without checks.
- ``close()`` stops accepting events, writes what is queued (``drain_timeout_s``), then calls
  ``on_close()``.
"""

from __future__ import annotations

import json
import logging
import queue
import threading
from abc import ABC, abstractmethod
from typing import Any, Dict, Optional

CAPTURE_LEVELS = ("metadata", "redacted", "full")
SUPPORTED_CAPTURE = ("metadata",)
# Content an event may carry; removed at capture level "metadata".
CONTENT_KEYS = frozenset({
    "prompt", "system_prompt", "response", "output", "input", "payload", "text", "content",
    "comment", "messages", "query", "answer", "arguments", "result", "document",
})
# Free text built from the request (exception messages, check messages that quote what they matched).
TEXT_KEYS = frozenset({"error", "message", "reason"})
_METADATA_DROP = CONTENT_KEYS | TEXT_KEYS
DEFAULT_QUEUE_SIZE = 10000
_STOP = object()


def capture_level(cfg: Optional[Dict[str, Any]]) -> str:
    """The ``capture`` value of a ``signals:`` block, checked. Raises ``ValueError`` for an unknown
    level or one this version cannot provide yet."""
    level = str((cfg or {}).get("capture", "metadata")).lower()
    if level not in CAPTURE_LEVELS:
        raise ValueError(f"signals.capture must be one of {CAPTURE_LEVELS}, got {level!r}")
    if level not in SUPPORTED_CAPTURE:
        raise ValueError(f"signals.capture: {level!r} is planned, not available: no framework event carries "
                         "content yet, so there is nothing to keep beyond 'metadata'")
    return level


def _strip(value: Any, keys: frozenset) -> Any:
    """``value`` with every mapping key in ``keys`` removed, in nested mappings and lists too."""
    if isinstance(value, dict):
        return {k: _strip(v, keys) for k, v in value.items() if k not in keys}
    if isinstance(value, (list, tuple)):
        return [_strip(v, keys) for v in value]
    return value


def _json_safe(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


class BaseSignalSink(ABC):
    """ABB: a destination for trace events. Subclasses implement ``write(event)``; optionally
    ``on_close()`` to release a file, producer or exporter."""

    #: Short name, used in logs and in ``signals.sink``.
    name: str = "signal_sink"

    def __init__(self, config: Optional[Dict[str, Any]] = None, *, app: Optional[str] = None,
                 root_config: Optional[Dict[str, Any]] = None):
        """``config`` is the ``signals:`` block, ``root_config`` the whole application config (for
        shared settings such as ``messaging``), ``app`` the application's name."""
        self.config = dict(config or {})
        self.root_config = root_config or {}
        self.app = app
        self.capture = capture_level(self.config)
        self.logger = logging.getLogger(f"k9.signals.{self.name}")
        self.drain_timeout_s = float(self.config.get("drain_timeout_s", 5.0))
        self._queue: "queue.Queue[Any]" = queue.Queue(maxsize=int(self.config.get("queue_size", DEFAULT_QUEUE_SIZE)))
        self._lock = threading.Lock()
        self._stats = {"queued": 0, "written": 0, "dropped": 0, "failed": 0}
        self._closed = False
        self._worker = threading.Thread(target=self._run, name=f"k9-signals-{self.name}", daemon=True)
        self._worker.start()

    # ── the trace bus calls this ───────────────────────────────────────────
    def __call__(self, event: Dict[str, Any]) -> None:
        if self._closed:
            self._count("dropped")
            return
        try:
            self._queue.put_nowait(event)
            self._count("queued")
        except queue.Full:
            dropped = self._count("dropped")
            if dropped == 1 or dropped % 1000 == 0:
                self.logger.warning("[%s] queue full (%d): %d events dropped so far; the sink is slower "
                                    "than the application", self.name, self._queue.maxsize, dropped)

    # ── subclasses ─────────────────────────────────────────────────────────
    @abstractmethod
    def write(self, event: Dict[str, Any]) -> None:
        """Record one event (already filtered to the capture level and JSON-safe). Raise on failure;
        the base counts and logs it."""

    def on_close(self) -> None:
        """Release resources after the queue is drained. Default: nothing."""

    # ── helpers ────────────────────────────────────────────────────────────
    def prepare(self, event: Dict[str, Any]) -> Dict[str, Any]:
        """The event as it is written: content and free text removed at ``metadata`` (at any depth),
        plain JSON types."""
        if self.capture == "metadata":
            event = _strip(event, _METADATA_DROP)
        return _json_safe(event)

    def stats(self) -> Dict[str, int]:
        """Counts since the sink was built: queued, written, dropped, failed, and pending (in the queue)."""
        with self._lock:
            out = dict(self._stats)
        out["pending"] = self._queue.qsize()
        return out

    def flush(self, timeout_s: Optional[float] = None) -> bool:
        """Wait until every queued event is written (or ``timeout_s``). Returns whether it emptied."""
        done = threading.Event()

        def _wait():
            self._queue.join()
            done.set()
        threading.Thread(target=_wait, daemon=True).start()
        return done.wait(self.drain_timeout_s if timeout_s is None else timeout_s)

    def close(self) -> None:
        """Stop accepting events, write what is queued, release resources. Safe to call twice."""
        if self._closed:
            return
        self._closed = True
        try:
            self._queue.put(_STOP, timeout=self.drain_timeout_s)
        except queue.Full:
            self.logger.warning("[%s] close: queue still full after %.1fs; %d events not written",
                                self.name, self.drain_timeout_s, self._queue.qsize())
        self._worker.join(self.drain_timeout_s)
        if self._worker.is_alive():
            self.logger.warning("[%s] close: %d events not written within %.1fs", self.name,
                                self._queue.qsize(), self.drain_timeout_s)
        try:
            self.on_close()
        except Exception as exc:
            self.logger.warning("[%s] close failed: %s", self.name, exc)

    # ── internals ──────────────────────────────────────────────────────────
    def _count(self, key: str) -> int:
        with self._lock:
            self._stats[key] += 1
            return self._stats[key]

    def _run(self) -> None:
        while True:
            event = self._queue.get()
            try:
                if event is _STOP:
                    return
                try:
                    self.write(self.prepare(event))
                    self._count("written")
                except Exception as exc:
                    failed = self._count("failed")
                    self.logger.warning("[%s] write failed on a %s event (%d failures so far): %s",
                                        self.name, event.get("type") if isinstance(event, dict) else "?",
                                        failed, exc)
            finally:
                self._queue.task_done()
