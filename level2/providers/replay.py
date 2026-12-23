"""Replays recordings through the same provider interface as a live feed.

Order: each file is replayed in recorded (arrival) order, never re-sorted, so
a late resync snapshot stays where the live tracker saw it. Several files are
merged by receive time, ties broken by the order of `paths`. Pacing follows
receive-time gaps; the VirtualClock follows event time and never goes back,
so windows and staleness behave the same at any replay speed.
"""
from __future__ import annotations

import asyncio
import dataclasses
import heapq
from typing import AsyncIterator, Awaitable, Callable, Dict, Iterator, List, Optional, Sequence, Set, Tuple

from level2.models import BookSnapshot, Granularity, MarketEvent, PriceScale, SequenceScope
from level2.providers.base import Capabilities, MarketDataProvider, SubscriptionResult
from level2.recorder import RecordingHeader, read_recording


class VirtualClock:
    def __init__(self, start_ns: int = 0):
        self._ns = start_ns

    def now_ns(self) -> int:
        return self._ns

    def advance_to(self, ns: int) -> None:
        if ns > self._ns:
            self._ns = ns


class ReplayProvider(MarketDataProvider):
    name = "replay"

    def __init__(self, paths: Sequence[str], speed: Optional[float], clock: VirtualClock,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        if speed is not None and speed <= 0:
            raise ValueError("speed must be positive or None")
        self.paths = list(paths)
        self.speed = speed
        self.clock = clock
        self.sleep = sleep
        self.headers: Dict[str, RecordingHeader] = {}
        self.depth: Dict[str, int] = {}
        self._caps: Optional[Capabilities] = None
        self._subscribed: List[str] = []
        self._last_snapshot: Dict[str, BookSnapshot] = {}

    async def connect(self) -> None:
        granularity, scope = Granularity.MBP, SequenceScope.NONE
        first = True
        shared: Dict[Tuple[str, str, str], Set[str]] = {}
        for path in self.paths:
            header, events = read_recording(path)
            self.headers.setdefault(header.symbol, header)
            snap = next(events)  # the reader guarantees a leading snapshot
            if first:
                granularity, scope, first = snap.source.granularity, snap.source.sequence_scope, False
            if snap.source.sequence_scope is SequenceScope.PER_CHANNEL:
                key = (snap.source.provider, snap.source.venue, snap.source.channel)
                shared.setdefault(key, set()).add(header.symbol)
            self.depth[header.symbol] = max(self.depth.get(header.symbol, 0), len(snap.bids), len(snap.asks))
        for (provider, venue, channel), symbols in shared.items():
            if len(symbols) > 1:  # checked per file, so path order cannot hide a shared domain
                raise ValueError(f"per_channel recordings are written one file per symbol; the shared sequence "
                                 f"order of {sorted(symbols)} on {provider}/{venue}/{channel} cannot be rebuilt "
                                 f"reliably, so they are replayed one symbol at a time")
        self._caps = Capabilities(granularity=granularity, max_depth=max(self.depth.values(), default=0),
                                  max_symbols=None, sequence_scope=scope, has_exchange_time=True,
                                  has_trade_aggressor=True, live=False)

    def capabilities(self) -> Capabilities:
        if self._caps is None:
            raise RuntimeError("connect() first")
        return self._caps

    def price_scale(self, symbol: str) -> Optional[PriceScale]:
        header = self.headers.get(symbol)
        return PriceScale(header.price_tick) if header else None

    async def subscribe(self, symbols: Sequence[str], depth: int) -> List[SubscriptionResult]:
        results = []
        for symbol in symbols:
            if symbol in self.headers:
                self._subscribed.append(symbol)
                results.append(SubscriptionResult(symbol, True, min(depth, self.depth[symbol]), ()))
            else:
                results.append(SubscriptionResult(symbol, False, 0, (), "not in recording"))
        return results

    def _keyed(self, index: int, events: Iterator[MarketEvent]) -> Iterator[Tuple[Tuple[int, int, int], MarketEvent]]:
        for line, event in enumerate(events):
            yield (event.time.received_ns, index, line), event

    async def events(self) -> AsyncIterator[MarketEvent]:
        wanted = set(self._subscribed)
        streams = []
        for index, path in enumerate(self.paths):
            header, events = read_recording(path)
            if header.symbol in wanted:
                streams.append(self._keyed(index, events))
        prev_received: Optional[int] = None
        for (received, _, _), event in heapq.merge(*streams, key=lambda item: item[0]):
            if self.speed is not None and prev_received is not None and received > prev_received:
                await self.sleep((received - prev_received) / 1e9 / self.speed)
            else:
                await asyncio.sleep(0)
            if prev_received is None or received > prev_received:
                prev_received = received
            self.clock.advance_to(event.time.event_ns)
            if isinstance(event, BookSnapshot):
                self._last_snapshot[event.symbol] = event
            yield event

    async def request_snapshot(self, symbol: str) -> BookSnapshot:
        """Replay cannot invent a book: return the latest recorded snapshot."""
        if symbol not in self._last_snapshot:
            raise KeyError(f"no snapshot of {symbol} replayed yet")
        return dataclasses.replace(self._last_snapshot[symbol], is_resync=True)

    async def close(self) -> None:
        return None
