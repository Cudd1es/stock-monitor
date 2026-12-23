"""Regression tests for round-3 review findings (docs/team/level2-m1/review.md, third section)."""
import asyncio
import dataclasses
import glob
import os

import pytest

from l2helpers import make_meta, make_snapshot, make_update
from level2.config import Level2Config
from level2.models import PriceScale, RunMode, SequenceScope, Side
from level2.providers.base import Capabilities, MarketDataProvider, SubscriptionResult
from level2.providers.mock import MockMarketDataProvider
from level2.providers.replay import ReplayProvider, VirtualClock
from level2.recorder import Recorder
from level2.service import ReconnectPolicy, run_service
from level2.tracker import BookTracker

CH = make_meta(sequence_scope=SequenceScope.PER_CHANNEL)
BIDS = [("100.00", 5)]
ASKS = [("100.05", 5)]


class GappyChannel(MarketDataProvider):
    """A and B share one channel; only B updates, and every second sequence is lost."""
    name = "gappy"

    def __init__(self, rounds):
        self.rounds = rounds
        self.seq = 0

    def capabilities(self):
        return Capabilities(granularity=CH.granularity, max_depth=10, max_symbols=None,
                            sequence_scope=SequenceScope.PER_CHANNEL, has_exchange_time=True,
                            has_trade_aggressor=True)

    async def connect(self):
        pass

    async def subscribe(self, symbols, depth):
        return [SubscriptionResult(s, True, depth, ("SIM",)) for s in symbols]

    def _stamp(self, e):
        return dataclasses.replace(e, time=dataclasses.replace(e.time, connection_epoch=self.connection_epoch))

    async def events(self):
        yield self._stamp(make_snapshot("AAA", 0, BIDS, ASKS, meta=CH))
        yield self._stamp(make_snapshot("BBB", 0, BIDS, ASKS, meta=CH))
        for _ in range(self.rounds):
            self.seq += 2  # the odd sequence never arrives
            yield self._stamp(make_update("BBB", self.seq, Side.BID, "100.01", self.seq, meta=CH))
            await asyncio.sleep(0)

    async def request_snapshot(self, symbol):
        return self._stamp(make_snapshot(symbol, self.seq, BIDS, ASKS, meta=CH, is_resync=True))

    async def close(self):
        pass


def test_r3_2_retry_counts_reset_for_whole_domain_after_success():
    cfg = Level2Config(enabled=True, symbols=("AAA", "BBB"))
    tracker = BookTracker(cfg)

    async def go():
        return await run_service(lambda: GappyChannel(rounds=6), cfg, tracker, None,
                                 ReconnectPolicy(1, 10, 1000), asyncio.Event())

    stats = asyncio.run(asyncio.wait_for(go(), timeout=5))
    assert stats.resyncs >= 6
    assert stats.snapshot_requests_abandoned == {}
    assert not tracker.sequencer.is_resyncing("AAA") and not tracker.sequencer.is_resyncing("BBB")


def test_r3_2_abandonment_reported_only_after_last_attempt_fails():
    from decimal import Decimal
    from level2.models import QualityStatus
    cfg = Level2Config(enabled=True, symbols=("AAA",), price_tick=Decimal("0.05"))
    requests = []

    class Counting(MockMarketDataProvider):
        async def request_snapshot(self, symbol):
            requests.append(symbol)
            return await super().request_snapshot(symbol)

    tracker = BookTracker(cfg)

    async def go():
        return await run_service(lambda: Counting(seed=1, n_events=30), cfg, tracker, None,
                                 ReconnectPolicy(1, 10, 1000), asyncio.Event())

    stats = asyncio.run(asyncio.wait_for(go(), timeout=5))
    assert len(requests) == 3
    assert stats.snapshot_requests_abandoned == {"AAA": 1}
    assert tracker.quality("AAA", 0).status is QualityStatus.UNAVAILABLE


@pytest.mark.parametrize("order", [("XXX", "AAA", "BBB"), ("AAA", "BBB", "XXX")])
def test_r3_11_shared_channel_files_refused_in_any_order(tmp_path, order):
    with Recorder(str(tmp_path), "mock", RunMode.MOCK, True, PriceScale()) as rec:
        rec.write(make_snapshot("XXX", 0, BIDS, ASKS))  # per-symbol
        rec.write(make_snapshot("AAA", 0, BIDS, ASKS, meta=CH))
        rec.write(make_snapshot("BBB", 0, BIDS, ASKS, meta=CH))
    by_symbol = {os.path.basename(p).split(".")[0]: p for p in glob.glob(os.path.join(str(tmp_path), "*", "*"))}
    paths = [by_symbol[s] for s in order]

    async def go():
        await ReplayProvider(paths, speed=None, clock=VirtualClock()).connect()

    with pytest.raises(ValueError, match="per_channel"):
        asyncio.run(go())


def test_r3_11_single_shared_channel_symbol_with_others_is_allowed(tmp_path):
    with Recorder(str(tmp_path), "mock", RunMode.MOCK, True, PriceScale()) as rec:
        rec.write(make_snapshot("XXX", 0, BIDS, ASKS))
        rec.write(make_snapshot("AAA", 0, BIDS, ASKS, meta=CH))
    paths = sorted(glob.glob(os.path.join(str(tmp_path), "*", "*")))

    async def go():
        p = ReplayProvider(paths, speed=None, clock=VirtualClock())
        await p.connect()
        return await p.subscribe(["XXX", "AAA"], 10)

    assert all(r.accepted for r in asyncio.run(go()))


class ThirdTimeLucky(GappyChannel):
    """One symbol, one gap; the first two snapshots are unusable, the third is valid."""

    def __init__(self):
        super().__init__(rounds=1)
        self.calls = 0

    async def events(self):
        yield self._stamp(make_snapshot("AAA", 0, BIDS, ASKS, meta=CH))
        self.seq = 2
        yield self._stamp(make_update("AAA", 2, Side.BID, "100.01", 2, meta=CH))

    async def request_snapshot(self, symbol):
        self.calls += 1
        bids = [("100.00001", 5)] if self.calls < 3 else BIDS  # misaligned with tick 0.0001
        return self._stamp(make_snapshot(symbol, self.seq, bids, ASKS, meta=CH, is_resync=True))


def test_r3_2_no_abandonment_when_last_attempt_succeeds():
    from level2.models import QualityStatus
    cfg = Level2Config(enabled=True, symbols=("AAA",))
    tracker = BookTracker(cfg)
    providers = []

    def factory():
        providers.append(ThirdTimeLucky())
        return providers[-1]

    async def go():
        return await run_service(factory, cfg, tracker, None, ReconnectPolicy(1, 10, 1000), asyncio.Event())

    stats = asyncio.run(asyncio.wait_for(go(), timeout=5))
    assert providers[0].calls == 3
    assert stats.snapshot_requests_abandoned == {}
    assert tracker.quality("AAA", 0).status is not QualityStatus.UNAVAILABLE
    assert not tracker.sequencer.is_resyncing("AAA")
