# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework

# File: k9_aif_abb/k9_core/streaming/base_stream_provider.py

class BaseStreamProvider:
    def connect(self):
        raise NotImplementedError
    def subscribe(self, topic, group_id, on_message):
        raise NotImplementedError
    def publish(self, topic, message):
        raise NotImplementedError