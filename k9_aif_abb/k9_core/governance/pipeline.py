# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework

import logging
import os
from typing import Any
from k9_aif_abb.k9_utils.config_flags import config_flag

log = logging.getLogger(__name__)


class GovernanceConfigError(RuntimeError):
    """Raised when governance is required but not configured."""


class NoopGovernance:
    """
    Passthrough governance — valid only in development/test environments.

    Do NOT use in production. Pass an explicit governance instance or set
    K9_ENV=development to permit this fallback.
    """

    def pre_process(self, payload: dict, ctx: dict | None = None) -> dict:
        return payload

    def post_process(self, payload: dict, ctx: dict | None = None) -> dict:
        return payload


def require_governance(governance: Any, env: str | None = None) -> Any:
    """
    Resolve the governance object for a component at initialisation time.

    Rules:
    - If *governance* is provided → use it as-is.
    - If *governance* is None and the environment is ``development`` or
      ``test`` → log a WARNING and fall back to :class:`NoopGovernance`.
    - If *governance* is None in any other environment → log an ERROR
      (misconfiguration is clearly visible) and still return
      :class:`NoopGovernance` so the process can start.  Components that
      *require* governed execution must call
      :py:meth:`BaseAgent.enforce_governance` inside ``execute()``; that
      is where the hard fail occurs.

    The resolved environment is taken from the *env* argument first, then
    the ``K9_ENV`` environment variable, defaulting to ``"production"``.
    """
    if governance is not None:
        return governance

    resolved_env = (env or os.getenv("K9_ENV", "production")).lower()

    if resolved_env in ("development", "dev", "test"):
        log.warning(
            "[Governance] No governance pipeline provided — using NoopGovernance "
            "(K9_ENV=%s). This is NOT safe for production.",
            resolved_env,
        )
    else:
        log.error(
            "[Governance] No governance pipeline configured (K9_ENV=%s). "
            "NoopGovernance is active — governed agents will refuse to execute. "
            "Pass an explicit governance instance or set K9_ENV=development.",
            resolved_env,
        )

    return NoopGovernance()

def governance_from_config(config: dict | None) -> Any:
    """Governance a component gets when none is passed in: built from the
    application's own config, so configuring it once covers every agent.

    ``security.shield.enabled: true`` → :class:`ShieldGovernance` over the
    whole config (it reads ``security.shield.ingress/egress.checks``).
    ``governance.guardian.required: true`` (1.34.0) with Guardian off → :class:`GovernanceConfigError`
    outside development/test: an enterprise can lock Guardian on whatever .env says.
    ``governance.guardian.enabled: true`` → :class:`GuardianGovernance`
    (Granite Guardian, the semantic layer; ``governance.guardian.model`` /
    ``on_unavailable``, default fail_closed).
    Both → :class:`ChainedGovernance`, Shield first (deterministic and cheap,
    so the obvious cases never reach the model), then Guardian.
    Neither → ``None`` (→ :func:`require_governance` decides).
    """
    cfg = config or {}
    stages = []
    shield = (cfg.get("security") or {}).get("shield") or {}
    if config_flag(shield.get("enabled")) is True:
        from k9_aif_abb.k9_security.vulnerability.shield_governance import ShieldGovernance
        stages.append(ShieldGovernance(cfg))
    guardian = (cfg.get("governance") or {}).get("guardian") or {}
    if isinstance(guardian, dict) and config_flag(guardian.get("required")) is True \
            and config_flag(guardian.get("enabled")) is not True:
        # Enterprise policy (1.34.0): ``required`` is written in the config file; ``enabled`` may come from
        # .env (K9_GUARDIAN_ENABLED). Required but off is refused outside development/test.
        msg = (f"governance.guardian.required is true but Guardian is off (enabled={guardian.get('enabled')!r}). "
               "Turn it on (K9_GUARDIAN_ENABLED=true) or remove 'required' from the config file.")
        if not is_permissive_env():
            raise GovernanceConfigError(msg)
        logging.getLogger(__name__).warning("[governance] %s Allowed only because K9_ENV is development/test.", msg)
    if isinstance(guardian, dict) and config_flag(guardian.get("enabled")) is True:
        from k9_aif_abb.k9_governance.guardian_governance import GuardianGovernance
        stages.append(GuardianGovernance(config=cfg))
    if not stages:
        return None
    if len(stages) == 1:
        return stages[0]
    from k9_aif_abb.k9_governance.chained_governance import ChainedGovernance
    return ChainedGovernance(*stages, config=cfg)


GOVERNANCE_SCOPES = ("boundary", "per_call")


def governance_scope(config: dict | None) -> str:
    """``governance.scope`` (1.21): where model calls made inside an agent are
    checked.

    ``boundary`` (default): an agent's input is checked before its
    ``execute()`` and its output after; the model calls it makes in between
    are covered by those two checks, not checked one by one.
    ``per_call``: every ``llm_invoke()`` is also checked on its own (prompt
    before the call, response after), so an intermediate model response is
    screened before the agent can act on it. Costs one check pair per call.
    """
    scope = str(((config or {}).get("governance") or {}).get("scope") or "boundary").lower()
    if scope not in GOVERNANCE_SCOPES:
        raise ValueError(f"governance.scope must be one of {GOVERNANCE_SCOPES}, not {scope!r}")
    return scope


def is_permissive_env(env: str | None = None) -> bool:
    """development / dev / test tolerate NoopGovernance; everything else
    (including K9_ENV unset, which means production) does not."""
    return (env or os.getenv("K9_ENV", "production")).lower() in ("development", "dev", "test")


def assert_governed(governance: Any, layer: str, logger: logging.Logger | None = None) -> None:
    """Refuse ungoverned execution outside development/test.

    Raises :class:`PermissionError` if *governance* is :class:`NoopGovernance`
    in production/staging; logs a warning and returns in development/test.
    Shared by :class:`BaseAgent` (called automatically around every
    ``execute()``) and the framework adapters (around ``execute_flow()``).
    """
    if not isinstance(governance, NoopGovernance):
        return
    env = os.getenv("K9_ENV", "production").lower()
    if is_permissive_env(env):
        (logger or log).warning(
            "[%s] NoopGovernance active in %s environment — proceeding without enforcement.", layer, env)
        return
    raise PermissionError(
        f"[{layer}] enforce_governance() failed: ungoverned execution refused — NoopGovernance is active "
        f"in {env!r} environment. "
        "Configure governance (e.g. security.shield.enabled: true, or pass governance=...)."
    )
