"""Gzip JSONL recordings, one file per symbol per exchange day.

Layout: <root>/<YYYY-MM-DD>/<SYMBOL>.jsonl.gz. Line 1 is a header; every file
starts with a snapshot so it can be replayed on its own. Files are written as
`<name>.partial` and renamed only when closed, so readers never see a file
that is still being written. A crash leaves a `.partial`; recover_partial()
salvages its complete lines on request.
"""
from __future__ import annotations

import gzip
import json
import os
import zlib
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import IO, Dict, Iterator, Optional, Tuple
from zoneinfo import ZoneInfo

from level2.models import BookSnapshot, MarketEvent, PriceScale, RunMode, event_from_dict, event_to_dict

FORMAT_VERSION = 1
PARTIAL = ".partial"
_READ_ERRORS = (EOFError, OSError, zlib.error, UnicodeDecodeError)


class RecordingError(Exception):
    pass


@dataclass(frozen=True)
class RecordingHeader:
    format_version: int
    provider: str
    symbol: str
    day: str
    price_tick: Decimal
    run_mode: RunMode
    simulated: bool

    def to_dict(self) -> dict:
        return {"kind": "header", "format_version": self.format_version, "provider": self.provider,
                "symbol": self.symbol, "day": self.day, "price_tick": str(self.price_tick),
                "run_mode": self.run_mode.value, "simulated": self.simulated}

    @staticmethod
    def from_dict(d: dict) -> "RecordingHeader":
        return RecordingHeader(format_version=d["format_version"], provider=d["provider"], symbol=d["symbol"],
                               day=d["day"], price_tick=Decimal(d["price_tick"]), run_mode=RunMode(d["run_mode"]),
                               simulated=bool(d["simulated"]))


def _dumps(obj: dict) -> str:
    return json.dumps(obj, separators=(",", ":")) + "\n"


@dataclass
class _OpenFile:
    day: str
    final: str
    handle: IO[str]


class Recorder:
    def __init__(self, root: str, provider: str, run_mode: RunMode, simulated: bool, scale: PriceScale,
                 tz: str = "America/New_York"):
        self.root = root
        self.provider = provider
        self.run_mode = run_mode
        self.simulated = simulated
        self.scale = scale
        self.tz = ZoneInfo(tz)
        self.skipped_before_snapshot: Dict[str, int] = {}
        self._open: Dict[str, _OpenFile] = {}

    def __enter__(self) -> "Recorder":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _day(self, event: MarketEvent) -> str:
        return datetime.fromtimestamp(event.time.event_ns / 1e9, self.tz).date().isoformat()

    def write(self, event: MarketEvent) -> bool:
        """Append an event. Returns False when it was skipped because its file
        has no snapshot yet; the caller should request one."""
        day = self._day(event)
        current = self._open.get(event.symbol)
        if current is not None and current.day != day:
            self._publish(event.symbol)
            current = None
        if current is None:
            if not isinstance(event, BookSnapshot):
                self.skipped_before_snapshot[event.symbol] = self.skipped_before_snapshot.get(event.symbol, 0) + 1
                return False
            current = self._start(event.symbol, day)
        current.handle.write(_dumps(event_to_dict(event)))
        return True

    def _start(self, symbol: str, day: str) -> _OpenFile:
        final = os.path.join(self.root, day, f"{symbol}.jsonl.gz")
        if os.path.exists(final) or os.path.exists(final + PARTIAL):
            raise RecordingError(f"{final} (or its .partial) already exists; refusing to overwrite")
        os.makedirs(os.path.dirname(final), exist_ok=True)
        handle = gzip.open(final + PARTIAL, "wt", encoding="utf-8")
        header = RecordingHeader(FORMAT_VERSION, self.provider, symbol, day, self.scale.tick, self.run_mode,
                                 self.simulated)
        handle.write(_dumps(header.to_dict()))
        opened = _OpenFile(day, final, handle)
        self._open[symbol] = opened
        return opened

    def _publish(self, symbol: str) -> None:
        f = self._open.pop(symbol)
        f.handle.close()
        os.replace(f.final + PARTIAL, f.final)

    def flush(self) -> None:
        for f in self._open.values():
            f.handle.flush()

    def close(self) -> None:
        for symbol in list(self._open):
            self._publish(symbol)


def _iter_lines(path: str) -> Iterator[Tuple[int, str]]:
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            for number, line in enumerate(f, start=1):
                yield number, line
    except _READ_ERRORS as e:
        raise RecordingError(f"{path}: unreadable or truncated recording ({e})") from e


def _parse(path: str, number: int, line: str) -> dict:
    if not line.endswith("\n"):
        raise RecordingError(f"{path}: line {number} is incomplete (truncated file)")
    try:
        return json.loads(line)
    except json.JSONDecodeError as e:
        raise RecordingError(f"{path}: line {number} is not valid JSON ({e})") from e


def read_recording(path: str) -> Tuple[RecordingHeader, Iterator[MarketEvent]]:
    """Read the header now; events are read lazily and raise RecordingError on damage."""
    if path.endswith(PARTIAL):
        raise RecordingError(f"{path} is a partial file; use recover_partial() first")
    lines = _iter_lines(path)
    try:
        number, line = next(lines)
    except StopIteration:
        raise RecordingError(f"{path}: empty recording")
    raw = _parse(path, number, line)
    if raw.get("kind") != "header" or raw.get("format_version") != FORMAT_VERSION:
        raise RecordingError(f"{path}: unsupported header or format_version {raw.get('format_version')!r}")
    try:
        header = RecordingHeader.from_dict(raw)
    except (KeyError, ValueError) as e:
        raise RecordingError(f"{path}: bad header ({e})") from e

    def events() -> Iterator[MarketEvent]:
        for n, text in lines:
            d = _parse(path, n, text)
            try:
                yield event_from_dict(d)
            except (KeyError, ValueError, TypeError) as e:
                raise RecordingError(f"{path}: line {n} is not a valid event ({e})") from e

    return header, events()


def recover_partial(path: str) -> str:
    """Copy every complete line of a crashed `.partial` file into its final name."""
    if not path.endswith(PARTIAL):
        raise RecordingError(f"{path} is not a partial file")
    final = path[: -len(PARTIAL)]
    if os.path.exists(final):
        raise RecordingError(f"{final} already exists; refusing to overwrite")
    kept = []
    try:
        for number, line in _iter_lines(path):
            if not line.endswith("\n"):
                break
            json.loads(line)
            kept.append(line)
    except (RecordingError, json.JSONDecodeError):
        pass  # everything after the first damaged point is lost by definition
    if not kept:
        raise RecordingError(f"{path}: nothing recoverable")
    with gzip.open(final, "wt", encoding="utf-8") as out:
        out.writelines(kept)
    os.remove(path)
    return final
