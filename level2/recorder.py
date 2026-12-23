"""Gzip JSONL recordings, one file per symbol per exchange day.

Layout: <root>/<YYYY-MM-DD>/<SYMBOL>.jsonl.gz. Line 1 is a header; every file
starts with a snapshot so it can be replayed on its own. Files are written as
`<name>.partial` (created exclusively) and published only when closed, with a
hard link that fails instead of overwriting an existing file. Readers never
see a file that is still being written. The writer flushes every
`flush_every` events so a crash leaves a `.partial` whose complete lines
recover_partial() can salvage on request. abort() closes without publishing.
"""
from __future__ import annotations

import gzip
import io
import json
import os
import tempfile
import zlib
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import IO, Dict, Iterator, Optional, Tuple
from zoneinfo import ZoneInfo

from level2.models import BookSnapshot, MarketEvent, PriceScale, RunMode, event_from_dict, event_to_dict

FORMAT_VERSION = 1
PARTIAL = ".partial"
RECOVERING = ".recovering"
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
    raw: IO[bytes]
    since_flush: int = 0


def _publish_no_overwrite(src: str, dst: str) -> None:
    """Give `src` the name `dst` unless `dst` already exists; then drop `src`."""
    try:
        os.link(src, dst)
    except FileExistsError:
        raise RecordingError(f"{dst} already exists; refusing to overwrite (kept {src})")
    except OSError as e:
        raise RecordingError(f"cannot publish {src} as {dst}: {e}") from e
    try:
        os.remove(src)
    except OSError as e:
        raise RecordingError(f"published {dst} but could not remove {src}: {e}") from e


class Recorder:
    def __init__(self, root: str, provider: str, run_mode: RunMode, simulated: bool, scale: PriceScale,
                 tz: str = "America/New_York", flush_every: int = 1000):
        self.root = root
        self.provider = provider
        self.run_mode = run_mode
        self.simulated = simulated
        self.scale = scale
        self.tz = ZoneInfo(tz)
        self.flush_every = flush_every
        self.skipped_before_snapshot: Dict[str, int] = {}
        self.late_dropped: Dict[str, int] = {}  # events older than the file already open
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
        if current is not None and day < current.day:
            # a late event from a day whose file is already closed: never reopen or reorder files
            self.late_dropped[event.symbol] = self.late_dropped.get(event.symbol, 0) + 1
            return True
        if current is not None and day > current.day:
            self._publish(event.symbol)
            current = None
        if current is None:
            if not isinstance(event, BookSnapshot):
                self.skipped_before_snapshot[event.symbol] = self.skipped_before_snapshot.get(event.symbol, 0) + 1
                return False
            current = self._start(event.symbol, day)
        try:
            current.handle.write(_dumps(event_to_dict(event)))
            current.since_flush += 1
            if current.since_flush >= self.flush_every:
                current.handle.flush()
                current.since_flush = 0
        except OSError as e:
            raise RecordingError(f"{current.final}{PARTIAL}: write failed: {e}") from e
        return True

    def _start(self, symbol: str, day: str) -> _OpenFile:
        final = os.path.join(self.root, day, f"{symbol}.jsonl.gz")
        if os.path.exists(final):
            raise RecordingError(f"{final} already exists; refusing to overwrite")
        try:
            os.makedirs(os.path.dirname(final), exist_ok=True)
            raw = open(final + PARTIAL, "xb")  # exclusive: a second writer fails here
        except FileExistsError:
            raise RecordingError(f"{final}{PARTIAL} already exists (another writer, or a crash to recover)")
        except OSError as e:
            raise RecordingError(f"{final}{PARTIAL}: cannot create: {e}") from e
        handle = io.TextIOWrapper(gzip.GzipFile(fileobj=raw, mode="wb"), encoding="utf-8")
        header = RecordingHeader(FORMAT_VERSION, self.provider, symbol, day, self.scale.tick, self.run_mode,
                                 self.simulated)
        handle.write(_dumps(header.to_dict()))
        opened = _OpenFile(day, final, handle, raw)
        self._open[symbol] = opened
        return opened

    @staticmethod
    def _close_handles(f: _OpenFile) -> None:
        try:
            f.handle.close()
        finally:
            f.raw.close()

    def _publish(self, symbol: str) -> None:
        f = self._open.pop(symbol)
        try:
            self._close_handles(f)
        except OSError as e:
            raise RecordingError(f"{f.final}{PARTIAL}: close failed: {e}") from e
        _publish_no_overwrite(f.final + PARTIAL, f.final)

    def flush(self) -> None:
        for f in self._open.values():
            f.handle.flush()
            f.since_flush = 0

    def close(self) -> None:
        """Publish every open file; report the first failure after trying them all."""
        errors = []
        for symbol in list(self._open):
            try:
                self._publish(symbol)
            except RecordingError as e:
                errors.append(e)
        if errors:
            raise errors[0]

    def abort(self) -> None:
        """Close without publishing: the `.partial` files stay for recover_partial()."""
        for symbol in list(self._open):
            f = self._open.pop(symbol)
            try:
                self._close_handles(f)
            except OSError:
                pass  # the partial file keeps whatever reached the disk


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
        count = 0
        for n, text in lines:
            d = _parse(path, n, text)
            try:
                event = event_from_dict(d)
            except (KeyError, ValueError, TypeError) as e:
                raise RecordingError(f"{path}: line {n} is not a valid event ({e})") from e
            if count == 0 and not isinstance(event, BookSnapshot):
                raise RecordingError(f"{path}: line {n}: the first event is not a snapshot")
            if event.source.simulated != header.simulated:
                raise RecordingError(f"{path}: line {n}: simulated flag contradicts the header")
            count += 1
            yield event
        if count == 0:
            raise RecordingError(f"{path}: no events after the header")

    return header, events()


def recover_partial(path: str) -> str:
    """Publish every complete line of a crashed `.partial` file under its final name.

    Needs the header and at least one complete first snapshot; otherwise the
    partial file is kept untouched. Works through a `.recovering` temp file so
    an interrupted recovery can simply be retried; each attempt uses its own temp file.
    """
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
            obj = json.loads(line)
            if number == 1 and (obj.get("kind") != "header" or obj.get("format_version") != FORMAT_VERSION):
                raise RecordingError(f"{path}: no valid header")
            if number == 2 and obj.get("kind") not in ("snapshot", "resync_snapshot"):
                raise RecordingError(f"{path}: the first event is not a snapshot")
            kept.append(line)
    except json.JSONDecodeError:
        pass  # everything after the first damaged line is lost by definition
    except RecordingError as e:
        if "truncated" not in str(e):
            raise
    if len(kept) < 2:
        raise RecordingError(f"{path}: no complete snapshot to recover; partial file kept")
    # a temp file of our own, so a concurrent or earlier recovery is never touched
    fd, temp = tempfile.mkstemp(prefix=os.path.basename(final) + RECOVERING + "-", dir=os.path.dirname(final) or ".")
    try:
        with os.fdopen(fd, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb") as gz:
            gz.write("".join(kept).encode("utf-8"))
        _publish_no_overwrite(temp, final)
    finally:
        if os.path.exists(temp):
            os.remove(temp)
    os.remove(path)
    return final
