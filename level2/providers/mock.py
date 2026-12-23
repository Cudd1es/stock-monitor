"""Seeded order book simulator for development and tests.

Every event is marked simulated. The generator keeps a ground-truth book per
symbol so request_snapshot() can return the true state, including changes
whose events were dropped by fault injection.
"""
from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass, field
from decimal import Decimal
from typing import AsyncIterator, Callable, Dict, FrozenSet, List, Optional, Sequence

from level2.models import (
    BookSnapshot,
    BookUpdate,
    EventTime,
    Granularity,
    MarketEvent,
    PriceLevel,
    SequenceScope,
    Side,
    SourceMeta,
    Trade,
    UpdateAction,
)
from level2.providers.base import Capabilities, MarketDataProvider, ProviderDisconnected, SubscriptionResult

META = SourceMeta(provider="mock", dataset="sim", venue="SIM", channel="sim", granularity=Granularity.MBP,
                  sequence_scope=SequenceScope.PER_SYMBOL, simulated=True)
CENT = Decimal("0.01")
MID_CENTS = 10_000  # 100.00


@dataclass(frozen=True)
class MockFaults:
    drop_sequences: FrozenSet[int] = frozenset()       # per-symbol sequences generated but not sent
    duplicate_sequences: FrozenSet[int] = frozenset()  # per-symbol sequences sent twice
    disconnect_after: Optional[int] = None             # raise ProviderDisconnected after N sent events


@dataclass
class _SymbolState:
    rng: random.Random
    seq: int = 0
    bids: Dict[int, int] = field(default_factory=dict)  # cents -> size
    asks: Dict[int, int] = field(default_factory=dict)


class MockMarketDataProvider(MarketDataProvider):
    name = "mock"

    def __init__(self, seed: int, n_events: int, max_symbols: int = 50, max_depth: int = 10,
                 start_ns: int = 1_700_000_000_000_000_000, step_ns: int = 1_000_000,
                 faults: MockFaults = MockFaults(), clock: Optional[Callable[[], int]] = None,
                 interval_s: float = 0.0):
        self.seed = seed
        self.n_events = n_events
        self.max_symbols = max_symbols
        self.max_depth = max_depth
        self.start_ns = start_ns
        self.step_ns = step_ns
        self.faults = faults
        self.clock = clock
        self.interval_s = interval_s  # real pause between events; 0 just yields to the loop
        self.connection_epoch = 0
        self.last_event_ns = start_ns
        self._symbols: List[str] = []
        self._depth = max_depth
        self._state: Dict[str, _SymbolState] = {}
        self._tick = 0
        self._connected = False

    def capabilities(self) -> Capabilities:
        return Capabilities(granularity=Granularity.MBP, max_depth=self.max_depth, max_symbols=self.max_symbols,
                            sequence_scope=SequenceScope.PER_SYMBOL, has_exchange_time=True,
                            has_trade_aggressor=True)

    async def connect(self) -> None:
        self._connected = True

    async def subscribe(self, symbols: Sequence[str], depth: int) -> List[SubscriptionResult]:
        self._depth = min(depth, self.max_depth)
        results = []
        for symbol in symbols:
            if len(self._symbols) >= self.max_symbols:
                results.append(SubscriptionResult(symbol, False, 0, (), "symbol limit"))
                continue
            self._symbols.append(symbol)
            results.append(SubscriptionResult(symbol, True, self._depth, ("SIM",)))
        return results

    async def close(self) -> None:
        self._connected = False

    # --- generation ------------------------------------------------------

    def _time(self, seq: int) -> EventTime:
        exchange_ns = self.start_ns + self._tick * self.step_ns
        self._tick += 1
        self.last_event_ns = exchange_ns
        received_ns = self.clock() if self.clock else exchange_ns
        return EventTime(received_ns=received_ns, exchange_ns=exchange_ns, sequence=seq,
                         connection_epoch=self.connection_epoch)

    @staticmethod
    def _levels(book: Dict[int, int], reverse: bool):
        return tuple(PriceLevel(Decimal(c) * CENT, s) for c, s in sorted(book.items(), reverse=reverse))

    def _snapshot(self, symbol: str, is_resync: bool) -> BookSnapshot:
        st = self._state[symbol]
        return BookSnapshot(symbol=symbol, time=self._time(st.seq), bids=self._levels(st.bids, True),
                            asks=self._levels(st.asks, False), source=META, is_resync=is_resync)

    def _init_symbol(self, symbol: str) -> None:
        rng = random.Random(f"{self.seed}:{symbol}")
        st = _SymbolState(rng=rng)
        for offset in range(1, self._depth + 1):
            st.bids[MID_CENTS - offset] = rng.randint(100, 1000)
            st.asks[MID_CENTS + offset] = rng.randint(100, 1000)
        self._state[symbol] = st

    def _next_event(self, symbol: str) -> MarketEvent:
        st = self._state[symbol]
        rng = st.rng
        st.seq += 1
        if rng.random() < 0.1 and st.bids and st.asks:
            aggressor = rng.choice([Side.BID, Side.ASK])
            cents = min(st.asks) if aggressor is Side.BID else max(st.bids)
            return Trade(symbol=symbol, time=self._time(st.seq), price=Decimal(cents) * CENT,
                         size=rng.randint(1, 200), aggressor=aggressor, source=META)
        side = rng.choice([Side.BID, Side.ASK])
        offset = rng.randint(1, self._depth)
        cents = MID_CENTS - offset if side is Side.BID else MID_CENTS + offset
        book = st.bids if side is Side.BID else st.asks
        if cents in book and rng.random() < 0.2:
            del book[cents]
            action, size = UpdateAction.DELETE, 0
        else:
            size = rng.randint(1, 1000)
            book[cents] = size
            action = UpdateAction.SET
        return BookUpdate(symbol=symbol, time=self._time(st.seq), side=side, action=action,
                          price=Decimal(cents) * CENT, size=size, source=META)

    async def events(self) -> AsyncIterator[MarketEvent]:
        sent = 0
        picker = random.Random(f"{self.seed}:pick")

        def check_disconnect():
            if self.faults.disconnect_after is not None and sent >= self.faults.disconnect_after:
                raise ProviderDisconnected(f"mock disconnect after {sent} events")

        for symbol in self._symbols:
            self._init_symbol(symbol)
            check_disconnect()
            yield self._snapshot(symbol, is_resync=False)
            sent += 1
            await asyncio.sleep(0)
        for _ in range(self.n_events):
            if not self._symbols:
                break
            symbol = picker.choice(self._symbols)
            event = self._next_event(symbol)
            seq = event.time.sequence
            if seq in self.faults.drop_sequences:
                continue
            copies = 2 if seq in self.faults.duplicate_sequences else 1
            for _ in range(copies):
                check_disconnect()
                yield event
                sent += 1
            await asyncio.sleep(self.interval_s)

    async def request_snapshot(self, symbol: str) -> BookSnapshot:
        if symbol not in self._state:
            raise KeyError(f"{symbol} is not subscribed")
        return self._snapshot(symbol, is_resync=True)
