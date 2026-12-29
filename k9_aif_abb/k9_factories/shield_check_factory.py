# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
ShieldCheckFactory (1.52.0): builds k9x_Shield's checks and chains from YAML.

The framework's own checks are listed in ``k9_security/vulnerability/checks.yaml``
(name, class, module). An application lists the checks each gate runs, in order,
in ``security.shield`` (or in its own file, ``security.shield.file: shield.yaml``),
the way ``filters.chain`` lists filters::

    security:
      shield:
        ingress:
          checks:
            - PromptInjectionCheck                 # a framework check, by name
            - name: FieldAnomalyCheck              # the application's own check
              class: FieldAnomalyCheck
              module: my_app.checks.field_anomaly
              max_fields: 40                       # its settings, given to its constructor
        check_config:                              # still read: settings by check name
          InputSizeCheck: {max_chars: 50000}
        chains:                                    # one named chain per place that runs checks
          router:
            ingress: {checks: [RequestFrequencyCheck, PromptInjectionCheck]}
          orchestrator:
            egress: {checks: [{name: PIIBoundaryCheck, block_on_match: true}]}

``ShieldCheckFactory.chain(config, "ingress", chain="router")`` builds a named chain;
``ShieldGovernance(config, chain="router")`` governs with one.

Strict on purpose, because a check that quietly does not run protects nothing:
an unknown name, a module that does not import or a class that is not a
``BaseVulnerabilityCheck`` raises when the chain is built; a framework check's
name taken by another class is refused unless the entry says ``replace: true``
(or ``register(..., replace=True)``); a name twice in one gate is refused.
Before 1.52.0 ShieldGovernance knew only a fixed dict of its own checks, so an
application's check could run only in a chain built by hand.
"""

from __future__ import annotations

import importlib
import logging
import os
from threading import Lock
from typing import Any, Dict, List, Optional, Type, Union

log = logging.getLogger("ShieldCheckFactory")

_CATALOG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "k9_security", "vulnerability", "checks.yaml")
_RESERVED = ("name", "class", "module", "replace")

Entry = Union[str, Dict[str, Any]]


def _load_catalog() -> Dict[str, str]:
    import yaml
    with open(_CATALOG, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    out: Dict[str, str] = {}
    for item in data.get("checks") or []:
        out[str(item["name"])] = f"{item['module']}:{item['class']}"
    return out


def _import(path: str):
    module, _, cls = path.partition(":")
    return getattr(importlib.import_module(module), cls)


class ShieldCheckFactory:
    """Static Factory: provisions ``BaseVulnerabilityCheck`` instances and ``VulnerabilityChain``s."""

    _framework: Optional[Dict[str, str]] = None              # checks.yaml, read once
    _registered: Dict[str, Type[Any]] = {}
    _lock = Lock()

    def __init__(self, *args, **kwargs):
        raise RuntimeError("ShieldCheckFactory is static and cannot be instantiated")

    # ── what is known ─────────────────────────────────────────────────────────

    @staticmethod
    def framework_checks() -> Dict[str, str]:
        """The framework's own checks from ``checks.yaml``: name -> ``module:Class``."""
        if ShieldCheckFactory._framework is None:
            with ShieldCheckFactory._lock:
                if ShieldCheckFactory._framework is None:
                    ShieldCheckFactory._framework = _load_catalog()
        return dict(ShieldCheckFactory._framework)

    @staticmethod
    def available() -> List[str]:
        return sorted(set(ShieldCheckFactory.framework_checks()) | set(ShieldCheckFactory._registered))

    @staticmethod
    def _known(name: str):
        """The class (or ``module:Class`` path) registered under ``name``, or None."""
        if name in ShieldCheckFactory._registered:
            return ShieldCheckFactory._registered[name]
        return ShieldCheckFactory.framework_checks().get(name)

    @staticmethod
    def _same(known, cls) -> bool:
        if known is cls:
            return True
        return isinstance(known, str) and known == f"{cls.__module__}:{cls.__name__}"

    # ── registering ───────────────────────────────────────────────────────────

    @staticmethod
    def register(name: str, check_cls: Type[Any], replace: bool = False) -> None:
        """Register a check class under ``name``. A name already taken by another class (a framework
        check included) is refused unless ``replace=True``. Registering the same class again is a no-op."""
        _require_check_class(name, check_cls)
        with ShieldCheckFactory._lock:
            known = ShieldCheckFactory._known(name)
            if known is not None and not ShieldCheckFactory._same(known, check_cls):
                if not replace:
                    raise ValueError(_taken(name, known))
                log.warning("ShieldCheckFactory: %r replaced by %s", name, check_cls.__qualname__)
            ShieldCheckFactory._registered[name] = check_cls

    @staticmethod
    def unregister(name: str) -> None:
        """Forget a registered check (tests). Framework checks stay."""
        with ShieldCheckFactory._lock:
            ShieldCheckFactory._registered.pop(name, None)

    # ── building ──────────────────────────────────────────────────────────────

    @staticmethod
    def create(entry: Entry, check_config: Optional[Dict[str, Dict[str, Any]]] = None):
        """Build one check from a gate's entry: a name, or a mapping with ``name:`` and optionally
        ``class:`` + ``module:`` (``replace: true`` to take a framework check's name) and its settings.
        Settings come from ``check_config[name]``, then the entry's own keys (which win)."""
        if isinstance(entry, str):
            name, spec = entry, {}
        elif isinstance(entry, dict) and (entry.get("name") or entry.get("class")):
            name, spec = str(entry.get("name") or entry["class"]), entry
        else:
            raise ValueError(f"security.shield check entry {entry!r}: give a name, or a mapping with name:")

        if spec.get("class"):
            if not spec.get("module"):
                raise ValueError(f"Shield check {name}: class: needs module:")
            cls = getattr(importlib.import_module(spec["module"]), spec["class"])
            _require_check_class(name, cls)
            known = ShieldCheckFactory._known(name)
            if known is not None and not ShieldCheckFactory._same(known, cls) and not spec.get("replace"):
                raise ValueError(_taken(name, known))
        else:
            known = ShieldCheckFactory._known(name)
            if known is None:
                raise ValueError(f"[ShieldGovernance] Unknown check: {name!r}. Available: "
                                 f"{ShieldCheckFactory.available()}; an application's own check needs "
                                 "class: and module:, or ShieldCheckFactory.register()")
            cls = _import(known) if isinstance(known, str) else known
            _require_check_class(name, cls)

        settings = dict((check_config or {}).get(name) or {})
        settings.update({k: v for k, v in spec.items() if k not in _RESERVED})
        instance = cls(config=settings or None)
        if name != cls.__name__:
            instance._check_name = name          # recorded under the name the config gave it
        return instance

    @staticmethod
    def build_chain(entries: List[Entry], *, strict: bool = False, fail_open: bool = True,
                    check_config: Optional[Dict[str, Dict[str, Any]]] = None):
        """A ``VulnerabilityChain`` of ``entries``, in order."""
        from k9_aif_abb.k9_security.vulnerability.vulnerability_chain import VulnerabilityChain
        chain = VulnerabilityChain(strict=strict, fail_open=fail_open)
        seen = set()
        for entry in entries or []:
            check = ShieldCheckFactory.create(entry, check_config)
            if check.check_name in seen:
                raise ValueError(f"Shield check {check.check_name!r} is listed twice in one gate")
            seen.add(check.check_name)
            chain.add(check)
        return chain

    @staticmethod
    def chain(config: Optional[Dict[str, Any]], gate: str, chain: Optional[str] = None):
        """The chain ``security.shield.<gate>.checks`` describes (``gate``: ``ingress`` or ``egress``), or with
        ``chain=``, ``security.shield.chains.<chain>.<gate>.checks``: one named chain per place that runs checks
        (``router``, ``orchestrator``, ...). The block's ``strict``, ``fail_open`` and ``check_config`` apply; a
        named chain's own win (``check_config`` merged check by check). A Router's ``_build_ingress_chain()`` or an
        Orchestrator's ``_build_egress_chain()`` returns it. A named chain that does not exist, or does not list
        ``gate``, raises: a gate asked for must be written down (``checks: []`` for none)."""
        if gate not in ("ingress", "egress"):
            raise ValueError(f"Shield gate {gate!r}: ingress or egress")
        cfg = chain_settings(config, chain)
        if chain is not None and "checks" not in (cfg.get(gate) or {}):
            raise ValueError(f"security.shield.chains.{chain} lists no {gate} checks")
        strict, fail_open = chain_policy(cfg)
        return ShieldCheckFactory.build_chain((cfg.get(gate) or {}).get("checks") or [], strict=strict,
                                              fail_open=fail_open, check_config=cfg.get("check_config") or {})


def shield_settings(config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The ``security.shield`` block, merged with ``security.shield.file`` when given (the file's keys win,
    as with ``router.file``). The file may hold the block itself or ``security: {shield: ...}`` /
    ``shield: ...``. A named file that is missing raises: no silent empty chains."""
    block = dict(((config or {}).get("security") or {}).get("shield") or {})
    path = block.get("file")
    if path:
        import yaml
        if not os.path.isfile(path):
            raise FileNotFoundError(f"security.shield.file {path!r} not found")
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        data = (data.get("security") or {}).get("shield", data) if "security" in data else data.get("shield", data)
        block.update(data or {})
    return block


def chain_settings(config: Optional[Dict[str, Any]], chain: Optional[str] = None) -> Dict[str, Any]:
    """The settings one chain runs with: the ``security.shield`` block (with its file), or with ``chain``, the
    block's ``enabled``, ``strict``, ``fail_open`` and ``check_config`` under ``chains.<chain>``'s own keys."""
    cfg = shield_settings(config)
    if chain is None:
        return cfg
    chains = cfg.get("chains") or {}
    if chain not in chains:
        raise ValueError(f"security.shield.chains has no {chain!r}; named: {sorted(chains)}")
    own = dict(chains[chain] or {})
    merged = {k: cfg[k] for k in ("enabled", "strict", "fail_open") if k in cfg}
    check_config = {name: dict(v or {}) for name, v in (cfg.get("check_config") or {}).items()}
    for name, v in (own.pop("check_config", None) or {}).items():
        check_config[name] = {**check_config.get(name, {}), **(v or {})}
    merged.update(own)
    merged["check_config"] = check_config
    return merged


def chain_policy(cfg: Dict[str, Any]):
    """``(strict, fail_open)`` for a shield block. ``fail_open`` unset follows ``K9_ENV`` (1.19.0):
    closed in production, open in development/test; an explicit value wins."""
    from k9_aif_abb.k9_utils.config_flags import config_flag
    strict = bool(config_flag(cfg.get("strict"), False))
    if cfg.get("fail_open") is None:
        from k9_aif_abb.k9_core.governance.pipeline import is_permissive_env
        return strict, is_permissive_env()
    return strict, bool(config_flag(cfg.get("fail_open"), True))


def check_names(entries: List[Entry]) -> List[str]:
    """The names a gate's entries give (for inspection and logs), without building anything."""
    out = []
    for e in entries or []:
        if isinstance(e, str):
            out.append(e)
        elif isinstance(e, dict) and (e.get("name") or e.get("class")):
            out.append(str(e.get("name") or e["class"]))
    return out


def _require_check_class(name: str, cls: Any) -> None:
    from k9_aif_abb.k9_security.vulnerability.base_vulnerability_check import BaseVulnerabilityCheck
    if not (isinstance(cls, type) and issubclass(cls, BaseVulnerabilityCheck)):
        raise TypeError(f"Shield check {name}: {cls!r} is not a BaseVulnerabilityCheck subclass")


def _taken(name: str, known) -> str:
    where = known if isinstance(known, str) else f"{known.__module__}:{known.__qualname__}"
    what = "the framework check" if name in ShieldCheckFactory.framework_checks() else "a check"
    return (f"Shield check {name!r}: {what} {name!r} is already {where}; "
            "say replace: true (or register(..., replace=True)) to replace it")
