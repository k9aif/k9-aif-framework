# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""K9X Signals contract (1.40.0): ``BaseSignalSink``, where trace events are recorded.

A sink receives every trace event (``k9_utils/trace_events.py``) once attached; the OOB sinks are in
``k9_signals/`` and ``SignalSinkFactory`` builds one from the ``signals:`` config."""

from k9_aif_abb.k9_core.signals.base_signal_sink import (
    CAPTURE_LEVELS,
    CONTENT_KEYS,
    TEXT_KEYS,
    BaseSignalSink,
)

__all__ = ["BaseSignalSink", "CAPTURE_LEVELS", "CONTENT_KEYS", "TEXT_KEYS"]
