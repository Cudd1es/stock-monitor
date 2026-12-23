import asyncio
from decimal import Decimal

import pytest

from level2.book import OrderBook
from level2.config import Level2Config
from level2.models import BookSnapshot, PriceScale, Trade, event_to_dict
from level2.providers.base import ProviderDisconnected
from level2.providers.mock import MockFaults, MockMarketDataProvider
from level2.tracker import BookTracker

SYMBOLS = ["AAA", "BBB"]


async def collect(provider, symbols=SYMBOLS, depth=10):
    await provider.connect()
    await provider.subscribe(symbols, depth)
    events = [e async for e in provider.events()]
    await provider.close()
    return events


def run(coro):
    return asyncio.run(coro)


def test_same_seed_same_events():
    a = run(collect(MockMarketDataProvider(seed=1, n_events=300)))
    b = run(collect(MockMarketDataProvider(seed=1, n_events=300)))
    c = run(collect(MockMarketDataProvider(seed=2, n_events=300)))
    assert [event_to_dict(e) for e in a] == [event_to_dict(e) for e in b]
    assert [event_to_dict(e) for e in a] != [event_to_dict(e) for e in c]
    assert len(a) == 300 + len(SYMBOLS)  # one snapshot per symbol, then n_events


def test_events_marked_simulated():
    events = run(collect(MockMarketDataProvider(seed=1, n_events=100)))
    assert all(e.source.simulated for e in events)
    assert any(isinstance(e, Trade) and e.aggressor is not None for e in events)


def truth_book(provider, symbol):
    snap = run(provider.request_snapshot(symbol))
    assert isinstance(snap, BookSnapshot) and snap.is_resync
    book = OrderBook(symbol, PriceScale())
    book.apply_snapshot(snap)
    return book


def test_feeding_tracker_matches_ground_truth():
    provider = MockMarketDataProvider(seed=3, n_events=500)
    tracker = BookTracker(Level2Config())
    for e in run(collect(provider)):
        tracker.on_event(e)
    for s in SYMBOLS:
        assert tracker.book(s).state_key() == truth_book(provider, s).state_key()
        assert tracker.quality(s, provider.last_event_ns).gaps == 0


def test_fault_gap_triggers_resync_and_recovers():
    provider = MockMarketDataProvider(seed=4, n_events=400, faults=MockFaults(drop_sequences=frozenset({50})))
    tracker = BookTracker(Level2Config())
    resync = set()
    for e in run(collect(provider)):
        resync |= tracker.on_event(e).resync_symbols
    assert resync  # at least one symbol hit the dropped sequence
    for s in resync:
        tracker.on_event(run(provider.request_snapshot(s)))
    for s in SYMBOLS:
        assert tracker.book(s).state_key() == truth_book(provider, s).state_key()
        assert not tracker.sequencer.is_resyncing(s)


def test_fault_duplicate_dropped():
    provider = MockMarketDataProvider(seed=5, n_events=200, faults=MockFaults(duplicate_sequences=frozenset({20})))
    events = run(collect(provider))
    assert len(events) == 200 + len(SYMBOLS) + len(SYMBOLS)  # seq 20 duplicated for each symbol that reached it
    tracker = BookTracker(Level2Config())
    for e in events:
        tracker.on_event(e)
    assert sum(tracker.quality(s, 0).duplicates_dropped for s in SYMBOLS) == len(SYMBOLS)
    for s in SYMBOLS:
        assert tracker.book(s).state_key() == truth_book(provider, s).state_key()


def test_disconnect_raises():
    provider = MockMarketDataProvider(seed=6, n_events=100, faults=MockFaults(disconnect_after=20))

    async def go():
        await provider.connect()
        await provider.subscribe(SYMBOLS, 10)
        got = []
        with pytest.raises(ProviderDisconnected):
            async for e in provider.events():
                got.append(e)
        return got

    assert len(run(go())) == 20


def test_events_carry_connection_epoch():
    provider = MockMarketDataProvider(seed=1, n_events=10)
    provider.connection_epoch = 3
    assert {e.time.connection_epoch for e in run(collect(provider))} == {3}


def test_subscribe_reports_granted_depth():
    async def go(p, symbols, depth):
        await p.connect()
        return await p.subscribe(symbols, depth)

    res = run(go(MockMarketDataProvider(seed=1, n_events=1, max_depth=5), ["AAA"], 10))
    assert res[0].accepted and res[0].depth_granted == 5
    res = run(go(MockMarketDataProvider(seed=1, n_events=1, max_symbols=1), ["AAA", "BBB"], 10))
    assert [r.accepted for r in res] == [True, False]
    assert res[1].reason == "symbol limit"
    caps = MockMarketDataProvider(seed=1, n_events=1, max_depth=5).capabilities()
    assert caps.max_depth == 5 and caps.has_trade_aggressor


def test_mock_book_respects_granted_depth():
    provider = MockMarketDataProvider(seed=7, n_events=300, max_depth=5)
    tracker = BookTracker(Level2Config())
    for e in run(collect(provider, depth=10)):
        tracker.on_event(e)
    from level2.models import Side
    assert len(tracker.book("AAA").levels(Side.BID)) <= 5
    assert tracker.book("AAA").best_bid().price < tracker.book("AAA").best_ask().price
    assert tracker.book("AAA").best_bid().price % Decimal("0.01") == 0
