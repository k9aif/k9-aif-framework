# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""K9X Signals OOB sinks (1.40.0): ``JsonlSignalSink``, ``KafkaSignalSink``, ``OTelSignalSink``.

Each extends ``BaseSignalSink`` (``k9_core/signals/``) and is built by ``SignalSinkFactory`` from the
``signals:`` config. Modules are imported only when their sink is configured, so the Kafka and
OpenTelemetry clients are needed only by the applications that use them."""
