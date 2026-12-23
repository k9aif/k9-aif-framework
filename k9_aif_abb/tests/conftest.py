# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""Unit tests run in the test environment.

K9_ENV unset means production, where an ungoverned agent refuses to run
(BaseAgent governance by construction). Most tests here build agents
without a governance pipeline on purpose, so the suite defaults to
K9_ENV=test; an explicit K9_ENV still wins, and the production behaviour
is tested explicitly in test_governance_by_construction.py.
"""

import os

os.environ.setdefault("K9_ENV", "test")
# k9_inspect asks PyPI for the latest k9-aif; tests stay offline (it falls back to the installed version).
os.environ.setdefault("K9_INSPECT_OFFLINE", "1")


import pytest


@pytest.fixture(autouse=True)
def _fresh_factories():
    """Each test starts with no configured factories: they keep one configuration per process
    and refuse a different one, so one test's configuration must not leak into the next."""
    from k9_aif_abb.k9_factories import reset_all
    from k9_aif_abb.k9_utils.trace_events import clear_trace_sinks, set_trace_app
    reset_all()
    clear_trace_sinks()          # trace sinks are per process too (1.40.0)
    set_trace_app(None)
    yield
    reset_all()
    clear_trace_sinks()
    set_trace_app(None)
