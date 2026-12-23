import asyncio
import glob
import os

from level2.config import Level2Config
from level2.models import PriceScale, QualityStatus, RunMode
from level2.providers.mock import MockFaults, MockMarketDataProvider
from level2.providers.replay import ReplayProvider, VirtualClock
from level2.recorder import Recorder
from level2.tracker import BookTracker

SYMBOLS = ["AAA", "BBB"]
CFG = Level2Config()


def record_mock(tmp_path, faults=MockFaults(), n_events=400):
    """Run a mock stream through a tracker and recorder; return the live tracker."""
    async def go():
        provider = MockMarketDataProvider(seed=11, n_events=n_events, faults=faults)
        tracker = BookTracker(CFG)
        with Recorder(str(tmp_path), "mock", RunMode.MOCK, True, PriceScale()) as rec:
            await provider.connect()
            await provider.subscribe(SYMBOLS, 10)
            async for e in provider.events():
                rec.write(e)
                for sym in tracker.on_event(e).resync_symbols:
                    snap = await provider.request_snapshot(sym)
                    rec.write(snap)
                    tracker.on_event(snap)
        return tracker
    return asyncio.run(go())


def replay(paths, speed, sleeps=None):
    clock = VirtualClock()

    async def fake_sleep(seconds):
        if sleeps is not None:
            sleeps.append(seconds)

    async def go():
        provider = ReplayProvider(paths, speed=speed, clock=clock, sleep=fake_sleep)
        tracker = BookTracker(CFG)
        await provider.connect()
        results = await provider.subscribe(SYMBOLS, 10)
        assert all(r.accepted for r in results)
        events = []
        async for e in provider.events():
            events.append(e)
            tracker.on_event(e)
        await provider.close()
        return tracker, events
    tracker, events = asyncio.run(go())
    return tracker, events, clock


def recordings(tmp_path):
    return sorted(glob.glob(os.path.join(str(tmp_path), "*", "*.jsonl.gz")))


def test_replay_reproduces_books(tmp_path):
    live = record_mock(tmp_path, faults=MockFaults(drop_sequences=frozenset({30})))
    replayed, events, _ = replay(recordings(tmp_path), speed=None)
    for s in SYMBOLS:
        assert replayed.book(s).state_key() == live.book(s).state_key()
        assert replayed.quality(s, 0).gaps == live.quality(s, 0).gaps
    ns = [e.time.event_ns for e in events]
    assert ns == sorted(ns)


def test_replay_speed_does_not_change_books(tmp_path):
    record_mock(tmp_path)
    paths = recordings(tmp_path)
    results = {}
    for speed in (1.0, 10.0, None):
        sleeps = []
        tracker, events, clock = replay(paths, speed, sleeps)
        span_s = (events[-1].time.event_ns - events[0].time.event_ns) / 1e9
        if speed is None:
            assert sleeps == []
        else:
            assert abs(sum(sleeps) - span_s / speed) < 1e-6
        results[speed] = (
            tuple(tracker.book(s).state_key() for s in SYMBOLS),
            tuple(tracker.quality(s, clock.now_ns()) for s in SYMBOLS),
        )
    assert results[1.0] == results[10.0] == results[None]


def test_replay_inherits_simulated_flag(tmp_path):
    record_mock(tmp_path, n_events=50)
    _, events, _ = replay(recordings(tmp_path), speed=None)
    assert events and all(e.source.simulated for e in events)


def test_stopped_stream_becomes_stale(tmp_path):
    record_mock(tmp_path, n_events=50)
    tracker, _, clock = replay(recordings(tmp_path), speed=None)
    assert tracker.quality("AAA", clock.now_ns()).status is QualityStatus.OK
    clock.advance_to(clock.now_ns() + 10_000_000_000)
    assert tracker.quality("AAA", clock.now_ns()).status is QualityStatus.STALE


def test_virtual_clock_never_moves_backwards():
    clock = VirtualClock()
    clock.advance_to(10)
    clock.advance_to(5)
    assert clock.now_ns() == 10


def test_replay_rejects_symbols_not_recorded(tmp_path):
    record_mock(tmp_path, n_events=20)

    async def go():
        p = ReplayProvider(recordings(tmp_path), speed=None, clock=VirtualClock())
        await p.connect()
        return await p.subscribe(["AAA", "ZZZ"], 10)

    res = asyncio.run(go())
    assert [r.accepted for r in res] == [True, False]
