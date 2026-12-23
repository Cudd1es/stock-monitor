import asyncio
import glob
import os

from level2.config import Level2Config, RecordConfig
from level2.models import PriceScale, RunMode
from level2.providers.mock import MockFaults, MockMarketDataProvider
from level2.providers.replay import ReplayProvider, VirtualClock
from level2.recorder import Recorder, read_recording
from level2.service import ReconnectPolicy, run_service
from level2.tracker import BookTracker

SYMBOLS = ("AAA", "BBB", "CCC")


async def no_sleep(_seconds):
    return None


def test_mock_record_replay_end_to_end(tmp_path):
    cfg = Level2Config(enabled=True, provider="mock", symbols=SYMBOLS,
                       record=RecordConfig(enabled=True, path=str(tmp_path)))
    policy = ReconnectPolicy.from_config(cfg)
    faults = MockFaults(drop_sequences=frozenset({25}), duplicate_sequences=frozenset({60}))

    async def live():
        tracker = BookTracker(cfg)
        with Recorder(cfg.record.path, "mock", RunMode.MOCK, True, PriceScale(cfg.price_tick)) as rec:
            stats = await run_service(lambda: MockMarketDataProvider(seed=21, n_events=900, faults=faults),
                                      cfg, tracker, rec, policy, asyncio.Event(), sleep=no_sleep)
        return stats, tracker

    stats, live_tracker = asyncio.run(live())
    assert stats.resyncs >= 1 and stats.reconnects == 0
    assert sum(live_tracker.quality(s, 0).duplicates_dropped for s in SYMBOLS) >= 1

    paths = sorted(glob.glob(os.path.join(str(tmp_path), "*", "*.jsonl.gz")))
    assert len(paths) == len(SYMBOLS)
    for p in paths:
        header, _ = read_recording(p)
        assert header.simulated is True and header.run_mode is RunMode.MOCK

    async def replay():
        tracker = BookTracker(cfg)
        stats = await run_service(lambda: ReplayProvider(paths, speed=None, clock=VirtualClock()),
                                  cfg, tracker, None, policy, asyncio.Event(), sleep=no_sleep)
        return stats, tracker

    replay_stats, replay_tracker = asyncio.run(replay())
    assert replay_stats.reconnects == 0
    for s in SYMBOLS:
        assert replay_tracker.book(s).state_key() == live_tracker.book(s).state_key()
        assert not replay_tracker.sequencer.is_resyncing(s)
