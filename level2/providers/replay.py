"""Replays recordings through the same provider interface as a live feed.

Time comes from a VirtualClock that follows event time, so windows and
staleness behave the same at any replay speed.
"""
from __future__ import annotations

import asyncio
import dataclasses
import heapq
from typing import AsyncIterator, Awaitable, Callable, Dict, List, Optional, Sequence

from level2.models import BookSnapshot, Granularity, MarketEvent, SequenceScope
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
        self._caps: Optional[Capabilities] = None
        self._subscribed: List[str] = []
        self._last_snapshot: Dict[str, BookSnapshot] = {}

    async def connect(self) -> None:
        granularity, scope, depth = Granularity.MBP, SequenceScope.NONE, 0
        first = True
        for path in self.paths:
            header, events = read_recording(path)
            self.headers.setdefault(header.symbol, header)
            for e in events:
                if first:
                    granularity, scope, first = e.source.granularity, e.source.sequence_scope, False
                if isinstance(e, BookSnapshot):
                    depth = max(depth, len(e.bids), len(e.asks))
                break  # every file starts with a snapshot
        self._caps = Capabilities(granularity=granularity, max_depth=depth, max_symbols=None,
                                  sequence_scope=scope, has_exchange_time=True, has_trade_aggressor=True,
                                  live=False)

    def capabilities(self) -> Capabilities:
        if self._caps is None:
            raise RuntimeError("connect() first")
        return self._caps

    async def subscribe(self, symbols: Sequence[str], depth: int) -> List[SubscriptionResult]:
        results = []
        for symbol in symbols:
            if symbol in self.headers:
                self._subscribed.append(symbol)
                results.append(SubscriptionResult(symbol, True, min(depth, self.capabilities().max_depth), ()))
            else:
                results.append(SubscriptionResult(symbol, False, 0, (), "not in recording"))
        return results

    async def events(self) -> AsyncIterator[MarketEvent]:
        wanted = set(self._subscribed)
        streams = []
        for path in self.paths:
            header, events = read_recording(path)
            if header.symbol in wanted:
                streams.append(events)
        merged = heapq.merge(*streams, key=lambda e: (e.time.event_ns, e.time.sequence or 0))
        prev_ns: Optional[int] = None
        for event in merged:
            ns = event.time.event_ns
            if self.speed is not None and prev_ns is not None and ns > prev_ns:
                await self.sleep((ns - prev_ns) / 1e9 / self.speed)
            else:
                await asyncio.sleep(0)
            prev_ns = ns
            self.clock.advance_to(ns)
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
