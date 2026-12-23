"""The optional `level2:` section of config.yaml.

Read independently of settings.load_settings, which ignores unknown top-level
sections. A missing file or section means the subsystem is off.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, fields
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Tuple

import yaml

from settings import normalize_symbol

PROVIDERS = ("mock", "replay")
MAX_DEPTH = 10


@dataclass(frozen=True)
class RecordConfig:
    enabled: bool = False
    path: str = "state/level2/recordings"


@dataclass(frozen=True)
class Level2Config:
    enabled: bool = False
    provider: str = "mock"
    depth: int = 10
    symbols: Tuple[str, ...] = ()
    stale_after_ms: int = 3000
    resync_buffer_max_events: int = 10000
    resync_buffer_max_ms: int = 5000
    heartbeat_timeout_ms: int = 10000
    reconnect_initial_ms: int = 500
    reconnect_max_ms: int = 30000
    price_tick: Decimal = Decimal("0.0001")
    record: RecordConfig = field(default_factory=RecordConfig)
    seed: int = 0


_POSITIVE_INTS = ("stale_after_ms", "resync_buffer_max_events", "resync_buffer_max_ms",
                  "heartbeat_timeout_ms", "reconnect_initial_ms", "reconnect_max_ms")


def _err(path: str, key: str, msg: str) -> ValueError:
    return ValueError(f"{path}: level2.{key} {msg}")


def _bool(path: str, key: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise _err(path, key, f"must be true or false, got {value!r}")
    return value


def _positive_int(path: str, key: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise _err(path, key, f"must be a positive integer, got {value!r}")
    return value


def _record(path: str, raw: Any) -> RecordConfig:
    if not isinstance(raw, dict):
        raise _err(path, "record", f"must be a mapping, got {raw!r}")
    allowed = {f.name for f in fields(RecordConfig)}
    for key in raw:
        if key not in allowed:
            raise _err(path, f"record.{key}", "is not a known setting")
    out: Dict[str, Any] = {}
    if "enabled" in raw:
        out["enabled"] = _bool(path, "record.enabled", raw["enabled"])
    if "path" in raw:
        if not isinstance(raw["path"], str) or not raw["path"].strip():
            raise _err(path, "record.path", f"must be a non-empty string, got {raw['path']!r}")
        out["path"] = raw["path"]
    return RecordConfig(**out)


def _symbols(path: str, raw: Any) -> Tuple[str, ...]:
    if not isinstance(raw, list):
        raise _err(path, "symbols", f"must be a list, got {raw!r}")
    out = []
    for item in raw:
        try:
            symbol = normalize_symbol(item)
        except ValueError as e:
            raise _err(path, "symbols", str(e))
        if symbol in out:
            raise _err(path, "symbols", f"lists {symbol} twice")
        out.append(symbol)
    return tuple(out)


def _tick(path: str, raw: Any) -> Decimal:
    if isinstance(raw, bool) or isinstance(raw, float) and not math.isfinite(raw):
        raise _err(path, "price_tick", f"must be a positive number, got {raw!r}")
    try:
        tick = Decimal(str(raw))
    except InvalidOperation:
        raise _err(path, "price_tick", f"must be a positive number, got {raw!r}")
    if not tick.is_finite() or tick <= 0:
        raise _err(path, "price_tick", f"must be a positive number, got {raw!r}")
    return tick


def load_level2_config(path: str = "config.yaml") -> Level2Config:
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
    except FileNotFoundError:
        return Level2Config()
    except yaml.YAMLError as e:
        raise ValueError(f"{path}: invalid YAML: {e}")
    if not isinstance(cfg, dict):
        raise ValueError(f"{path}: expected a mapping at the top level")
    raw = cfg.get("level2")
    if raw is None:
        return Level2Config()
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: level2 must be a mapping, got {raw!r}")

    allowed = {f.name for f in fields(Level2Config)}
    for key in raw:
        if key not in allowed:
            raise _err(path, key, "is not a known setting")

    out: Dict[str, Any] = {}
    if "enabled" in raw:
        out["enabled"] = _bool(path, "enabled", raw["enabled"])
    if "provider" in raw:
        if raw["provider"] not in PROVIDERS:
            raise _err(path, "provider", f"must be one of {PROVIDERS}, got {raw['provider']!r}")
        out["provider"] = raw["provider"]
    if "depth" in raw:
        depth = _positive_int(path, "depth", raw["depth"])
        if depth > MAX_DEPTH:
            raise _err(path, "depth", f"must be 1..{MAX_DEPTH}, got {depth}")
        out["depth"] = depth
    if "symbols" in raw:
        out["symbols"] = _symbols(path, raw["symbols"])
    for key in _POSITIVE_INTS:
        if key in raw:
            out[key] = _positive_int(path, key, raw[key])
    if "price_tick" in raw:
        out["price_tick"] = _tick(path, raw["price_tick"])
    if "record" in raw:
        out["record"] = _record(path, raw["record"])
    if "seed" in raw:
        seed = raw["seed"]
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise _err(path, "seed", f"must be an integer, got {seed!r}")
        out["seed"] = seed
    return Level2Config(**out)
