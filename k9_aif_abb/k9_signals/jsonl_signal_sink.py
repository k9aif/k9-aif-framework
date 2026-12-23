# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""JsonlSignalSink: trace events as JSON lines in a local file (development, a single host).

Config::

    signals:
      sink: jsonl
      jsonl: {path: ./runtime/signals/{app}.jsonl}   # default; {app} is the application's name

One event per line, appended; the file is flushed after each event. No rotation: use logrotate
(``copytruncate``) or the Kafka sink for long-running production use.
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict

from k9_aif_abb.k9_core.signals.base_signal_sink import BaseSignalSink

DEFAULT_PATH = "./runtime/signals/{app}.jsonl"


class JsonlSignalSink(BaseSignalSink):
    name = "jsonl"

    def __init__(self, config=None, *, app=None, root_config=None):
        opts = dict((config or {}).get("jsonl") or {})
        self.path = os.path.abspath(str(opts.get("path", DEFAULT_PATH)).format(app=app or "app"))
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._fh = open(self.path, "a", encoding="utf-8")
        super().__init__(config, app=app, root_config=root_config)
        self.logger.info("[jsonl] trace events -> %s", self.path)

    def write(self, event: Dict[str, Any]) -> None:
        self._fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        self._fh.flush()

    def on_close(self) -> None:
        self._fh.close()
