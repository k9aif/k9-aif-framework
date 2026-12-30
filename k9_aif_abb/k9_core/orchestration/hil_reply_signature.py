# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
Signed HIL replies (1.53.0): the Router resumes a flow only on a decision K9X HIL signed.

K9X HIL signs each reply with ``HIL_REPLY_SECRET``; the Router checks it with the same value in
``K9_HIL_REPLY_SECRET``. The signature covers every field of the reply (the case, the action, who decided and in which
role, when, the comment), so none can be changed or moved to another case. It says who sent the reply, not that they
may decide: the Router also checks the role, and ``hil_resume`` that the case is open and unused.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from typing import Any, Dict

SECRET_ENV = "K9_HIL_REPLY_SECRET"
FIELD = "signature"
_PREFIX = "hmac-sha256:"


def signature_of(reply: Dict[str, Any], secret: str) -> str:
    body = json.dumps({k: v for k, v in reply.items() if k != FIELD}, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True)
    return _PREFIX + hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()


def reply_secret() -> str:
    return os.environ.get(SECRET_ENV, "")


def is_signed(reply: Dict[str, Any], secret: str) -> bool:
    given = reply.get(FIELD)
    return isinstance(given, str) and hmac.compare_digest(given.encode(), signature_of(reply, secret).encode())
