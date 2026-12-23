# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""KafkaSignalSink: trace events to a Kafka / Redpanda topic, through ``K9EventBus``.

Config::

    signals:
      sink: kafka
      kafka:
        topic: k9x.signals.{app}      # default; {app} is the application's name
        broker_url: ...               # default: messaging.broker_url, then $KAFKA_BROKER, then localhost:9092

Security (``security_protocol``, ``sasl_mechanism``) follows the ``messaging:`` block; credentials
come from the environment, as for the application's own bus. The K9X Signals app consumes
``k9x.signals.*``.

**Kafka ownership holds.** The sink is built by the process's Router or Orchestrator
(``SignalSinkFactory.configure``); agents never get a bus and never publish. Events an agent's
code causes reach Kafka only through the trace bus and this sink.

**Production:** a broker that cannot be reached at start-up raises ``MessagingUnavailableError``
(``K9EventBus``), so an application with Signals on does not start without its record.
"""

from __future__ import annotations

import os
from typing import Any, Dict

from k9_aif_abb.k9_core.signals.base_signal_sink import BaseSignalSink

DEFAULT_TOPIC = "k9x.signals.{app}"


class KafkaSignalSink(BaseSignalSink):
    name = "kafka"

    def __init__(self, config=None, *, app=None, root_config=None, bus=None):
        """``bus``: an object with ``publish_to(topic, event)`` and ``close()`` (tests, or a bus the
        application already built). Default: a new ``K9EventBus``."""
        opts = dict((config or {}).get("kafka") or {})
        self.topic = str(opts.get("topic", DEFAULT_TOPIC)).format(app=app or "app")
        if bus is None:
            from k9_aif_abb.k9_core.messaging.k9_event_bus import K9EventBus
            msg = dict((root_config or {}).get("messaging") or {})
            bus = K9EventBus(
                broker_url=opts.get("broker_url") or msg.get("broker_url")
                or os.environ.get("KAFKA_BROKER", "localhost:9092"),
                topic=self.topic,
                group_id=f"k9x-signals-{app or 'app'}",
                security_protocol=msg.get("security_protocol", "PLAINTEXT"),
                sasl_mechanism=msg.get("sasl_mechanism", "PLAIN"),
                config=root_config,
            )
        self.bus = bus
        super().__init__(config, app=app, root_config=root_config)
        self.logger.info("[kafka] trace events -> topic %s", self.topic)

    def write(self, event: Dict[str, Any]) -> None:
        self.bus.publish_to(self.topic, event)

    def on_close(self) -> None:
        self.bus.close()
