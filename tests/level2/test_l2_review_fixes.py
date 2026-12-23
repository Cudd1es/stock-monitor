"""Regression tests for the M1 review findings in docs/team/level2-m1/review.md (F1-F14)."""
import asyncio
import glob
import gzip
import logging
import os
from decimal import Decimal

import pytest

from l2helpers import BASE_NS, make_meta, make_snapshot, make_update
from level2.config import Level2Config
from level2.models import PriceScale, QualityStatus, RunMode, SequenceScope, Side, event_to_dict
from level2.providers.base import ProviderDisconnected
from level2.providers.mock import MockFaults, MockMarketDataProvider
from level2.providers.replay import ReplayProvider, VirtualClock
from level2.recorder import Recorder, RecordingError, read_recording, recover_partial
from level2.sequencer import Sequencer
from level2.service import ReconnectPolicy, main, run_service
from level2.tracker import BookTracker

BIDS = [("100.00", 5)]
ASKS = [("100.05", 5)]
CH = make_meta(sequence_scope=SequenceScope.PER_CHANNEL)
NONE_META = make_meta(sequence_scope=SequenceScope.NONE)


async def no_sleep(_s):
    return None


def seqs(out):
    return [e.time.sequence for e in out.apply]


def write_recording(root, events, scale=PriceScale(), simulated=True):
    with Recorder(str(root), "mock", RunMode.MOCK, simulated, scale) as rec:
        for e in events:
            rec.write(e)
    return sorted(glob.glob(os.path.join(str(root), "*", "*.jsonl.gz")))


def service(factory, cfg, policy=None, recorder=None, stop=None, sleep=no_sleep, tracker=None):
    tracker = tracker or BookTracker(cfg)
    policy = policy or ReconnectPolicy(500, 4000, 1000)

    async def go():
        return await run_service(factory, cfg, tracker, recorder, policy, stop or asyncio.Event(), sleep=sleep)

    return asyncio.run(asyncio.wait_for(go(), timeout=5)), tracker


# --- F1: per-channel resync with snapshots at different sequences -------------

def test_f1_per_channel_symbols_stay_resyncing_until_domain_completes():
    s = Sequencer(100, 5000)
    s.process(make_snapshot("AAA", 99, BIDS, ASKS, meta=CH))
    s.process(make_snapshot("BBB", 99, BIDS, ASKS, meta=CH))
    s.process(make_update("BBB", 102, Side.BID, "100.01", 1, meta=CH))
    s.process(make_snapshot("AAA", 102, BIDS, ASKS, meta=CH, is_resync=True))
    assert s.is_resyncing("AAA")  # BBB has not resynced, so the domain is not proven continuous


def test_f1_later_events_between_snapshots_are_applied_or_skipped_per_symbol():
    s = Sequencer(100, 5000)
    s.process(make_snapshot("AAA", 99, BIDS, ASKS, meta=CH))
    s.process(make_snapshot("BBB", 99, BIDS, ASKS, meta=CH))
    s.process(make_update("BBB", 102, Side.BID, "100.01", 1, meta=CH))
    s.process(make_snapshot("AAA", 102, BIDS, ASKS, meta=CH, is_resync=True))
    s.process(make_snapshot("BBB", 105, BIDS, ASKS, meta=CH, is_resync=True))
    assert not s.is_resyncing("AAA") and not s.is_resyncing("BBB")
    assert seqs(s.process(make_update("AAA", 103, Side.BID, "100.02", 1, meta=CH))) == [103]
    covered = s.process(make_update("BBB", 104, Side.BID, "100.02", 1, meta=CH))
    assert covered.apply == () and covered.dropped == "covered_by_snapshot"
    assert seqs(s.process(make_update("AAA", 105, Side.BID, "100.03", 1, meta=CH))) == [105]
    assert seqs(s.process(make_update("BBB", 106, Side.BID, "100.03", 1, meta=CH))) == [106]


# --- F2: rejected snapshots never count as a synchronized book ------------------

def test_f2_rejected_initial_snapshot_keeps_symbol_unavailable():
    t = BookTracker(Level2Config())
    out = t.on_event(make_snapshot("AAA", 0, [("1.00001", 5)], [("1.01", 5)], exchange_ns=BASE_NS))
    assert out.resync_symbols == frozenset({"AAA"})
    t.on_event(make_update("AAA", 1, Side.BID, "1.00", 3, exchange_ns=BASE_NS))
    assert t.quality("AAA", BASE_NS).status is QualityStatus.UNAVAILABLE
    assert t.book("AAA").best_bid() is None


def test_f2_rejected_resync_snapshot_does_not_replay_onto_old_book():
    t = BookTracker(Level2Config(price_tick=Decimal("0.01")))
    t.on_event(make_snapshot("AAA", 100, BIDS, ASKS))
    before = t.book("AAA").state_key()
    t.on_event(make_update("AAA", 102, Side.BID, "100.02", 7))
    t.on_event(make_update("AAA", 103, Side.ASK, "100.04", 2))
    out = t.on_event(make_snapshot("AAA", 102, [("100.005", 7)], ASKS, is_resync=True))
    assert out.resync_symbols == frozenset({"AAA"})
    assert t.sequencer.is_resyncing("AAA")
    assert t.book("AAA").state_key() == before


# --- F3: connection epochs are enforced for every event -----------------------

def test_f3_old_epoch_dropped_even_without_sequence():
    t = BookTracker(Level2Config(price_tick=Decimal("0.01")))
    t.on_event(make_snapshot("AAA", None, BIDS, ASKS, meta=NONE_META, epoch=0))
    t.begin_epoch(1)
    before = t.book("AAA").state_key()
    t.on_event(make_update("AAA", None, Side.BID, "100.01", 9, meta=NONE_META, epoch=0))
    assert t.book("AAA").state_key() == before
    assert t.quality("AAA", 0).stale_epoch_dropped == 1


def test_f3_old_epoch_dropped_before_new_epoch_arrives():
    t = BookTracker(Level2Config(price_tick=Decimal("0.01")))
    t.on_event(make_snapshot("AAA", 1, BIDS, ASKS, epoch=0))
    t.begin_epoch(1)
    t.on_event(make_update("AAA", 2, Side.BID, "100.01", 9, epoch=0))
    assert t.quality("AAA", 0).stale_epoch_dropped == 1
    assert t.sequencer.is_resyncing("AAA")


def test_f3_service_announces_new_epoch_to_tracker():
    made = []

    def factory():
        p = MockMarketDataProvider(seed=1, n_events=100,
                                   faults=MockFaults(disconnect_after=10) if not made else MockFaults())
        made.append(p)
        return p

    stats, tracker = service(factory, Level2Config(enabled=True, symbols=("AAA",)))
    assert stats.reconnects == 1 and tracker.sequencer.min_epoch == 1


# --- F4: replay is not subject to live heartbeats; replay quality uses replay time

def test_f4_replay_at_real_speed_is_complete(tmp_path):
    step = 50_000_000  # 50 ms between events
    events = [make_snapshot("AAA", 0, BIDS, ASKS, exchange_ns=BASE_NS, received_ns=BASE_NS)] + [
        make_update("AAA", i, Side.BID, "100.01", i, exchange_ns=BASE_NS + i * step, received_ns=BASE_NS + i * step)
        for i in range(1, 5)]
    paths = write_recording(tmp_path, events)
    cfg = Level2Config(enabled=True, symbols=("AAA",))
    stats, tracker = service(lambda: ReplayProvider(paths, speed=1.0, clock=VirtualClock()), cfg,
                             policy=ReconnectPolicy(500, 4000, 10), sleep=asyncio.sleep)
    assert stats.events == 5 and stats.heartbeat_timeouts == 0
    assert tracker.book("AAA").best_bid().size == 4


def test_f4_cli_replay_reports_quality_in_replay_time(tmp_path, caplog):
    paths = write_recording(tmp_path / "rec", [make_snapshot("AAA", 0, BIDS, ASKS, exchange_ns=BASE_NS)])
    cfg = tmp_path / "c.yaml"
    cfg.write_text("level2:\n  enabled: true\n  provider: replay\n  symbols: [AAA]\n")
    caplog.set_level(logging.INFO, logger="level2.service")
    assert main(["--config", str(cfg), "--replay", *paths]) == 0
    finals = [r for r in caplog.records if r.getMessage() == "final quality"]
    assert finals and finals[0].status == "ok"
    assert finals[0].run_mode == "replay" and finals[0].simulated is True  # F13


# --- F5: replay uses each recording's price scale ------------------------------

def test_f5_replay_uses_recorded_price_tick(tmp_path):
    paths = write_recording(tmp_path, [make_snapshot("AAA", 0, [("0.5001", 5)], [("0.5010", 5)])])
    cfg = Level2Config(enabled=True, symbols=("AAA",), price_tick=Decimal("0.01"))
    _, tracker = service(lambda: ReplayProvider(paths, speed=None, clock=VirtualClock()), cfg)
    assert tracker.book("AAA").best_bid().price == Decimal("0.5001")


# --- F6: stop, cancellation and hung requests --------------------------------

def test_f6_stop_wins_over_an_always_ready_stream():
    cfg = Level2Config(enabled=True, symbols=("AAA",))

    async def go():
        stop = asyncio.Event()
        asyncio.get_running_loop().call_later(0.05, stop.set)
        return await run_service(lambda: MockMarketDataProvider(seed=1, n_events=10**9), cfg, BookTracker(cfg),
                                 None, ReconnectPolicy(500, 4000, 1000), stop, sleep=no_sleep)

    stats = asyncio.run(asyncio.wait_for(go(), timeout=3))
    assert stats.events > 0


class HungSnapshotMock(MockMarketDataProvider):
    async def request_snapshot(self, symbol):
        await asyncio.sleep(3600)


def test_f6_hung_snapshot_request_times_out_and_reconnects():
    made = []

    def factory():
        cls = HungSnapshotMock if not made else MockMarketDataProvider
        p = cls(seed=1, n_events=200, faults=MockFaults(drop_sequences=frozenset({20})) if not made else MockFaults())
        made.append(p)
        return p

    stats, _ = service(factory, Level2Config(enabled=True, symbols=("AAA",)),
                       policy=ReconnectPolicy(1, 10, 50))
    assert stats.reconnects == 1


class ExplodingMock(MockMarketDataProvider):
    closed = False

    async def events(self):
        raise RuntimeError("adapter bug")
        yield  # pragma: no cover

    async def close(self):
        ExplodingMock.closed = True


def test_f6_provider_closed_on_unexpected_error():
    with pytest.raises(RuntimeError):
        service(lambda: ExplodingMock(seed=1, n_events=1), Level2Config(enabled=True, symbols=("AAA",)))
    assert ExplodingMock.closed


class FailingConnect(MockMarketDataProvider):
    async def connect(self):
        raise OSError("refused")


def test_f6_stop_interrupts_backoff():
    cfg = Level2Config(enabled=True, symbols=("AAA",))

    async def go():
        stop = asyncio.Event()
        asyncio.get_running_loop().call_later(0.05, stop.set)
        return await run_service(lambda: FailingConnect(seed=1, n_events=1), cfg, BookTracker(cfg), None,
                                 ReconnectPolicy(10_000, 10_000, 1000), stop)

    stats = asyncio.run(asyncio.wait_for(go(), timeout=3))
    assert stats.reconnects == 1


# --- F7: grants are per connection and per symbol ------------------------------

def test_f7_all_rejected_after_reconnect_stops():
    made = []

    def factory():
        if not made:
            p = MockMarketDataProvider(seed=1, n_events=50, faults=MockFaults(disconnect_after=5))
        else:
            p = MockMarketDataProvider(seed=1, n_events=50, max_symbols=0)
        made.append(p)
        return p

    stats, _ = service(factory, Level2Config(enabled=True, symbols=("AAA",)))
    assert len(made) == 2 and stats.granted_depth == {}
    assert stats.rejected_symbols == ("AAA",)


def test_f7_replay_reports_depth_per_symbol(tmp_path):
    a = make_snapshot("AAA", 0, [("100.00", 1)], [("100.05", 1)])
    b = make_snapshot("BBB", 0, [(f"{100 - i / 100:.2f}", 1) for i in range(10)],
                      [(f"{100.05 + i / 100:.2f}", 1) for i in range(10)])
    paths = write_recording(tmp_path, [a, b])

    async def go():
        p = ReplayProvider(paths, speed=None, clock=VirtualClock())
        await p.connect()
        return await p.subscribe(["AAA", "BBB"], 10)

    res = asyncio.run(go())
    assert {r.symbol: r.depth_granted for r in res} == {"AAA": 1, "BBB": 10}


# --- F8/F9: recovery and overwrite safety --------------------------------------

def _partial_with(tmp_path, text):
    p = tmp_path / "MSFT.jsonl.gz.partial"
    with gzip.open(p, "wt") as f:
        f.write(text)
    return p


HEADER = ('{"kind":"header","format_version":1,"provider":"mock","symbol":"MSFT","day":"2025-12-23",'
          '"price_tick":"0.0001","run_mode":"mock","simulated":true}\n')


def test_f8_recover_refuses_header_only_and_keeps_partial(tmp_path):
    p = _partial_with(tmp_path, HEADER + '{"kind":"snapshot","sym')
    with pytest.raises(RecordingError):
        recover_partial(str(p))
    assert p.exists() and not (tmp_path / "MSFT.jsonl.gz").exists()


def test_f8_reader_rejects_header_only_file(tmp_path):
    p = tmp_path / "MSFT.jsonl.gz"
    with gzip.open(p, "wt") as f:
        f.write(HEADER)
    with pytest.raises(RecordingError, match="no events"):
        list(read_recording(str(p))[1])


def test_f8_reader_rejects_file_not_starting_with_snapshot(tmp_path):
    p = tmp_path / "MSFT.jsonl.gz"
    upd = make_update("MSFT", 1, Side.BID, "100.00", 1)
    import json
    with gzip.open(p, "wt") as f:
        f.write(HEADER + json.dumps(event_to_dict(upd)) + "\n")
    with pytest.raises(RecordingError, match="snapshot"):
        list(read_recording(str(p))[1])


def test_f8_recover_ignores_stale_temp_from_earlier_attempt(tmp_path):
    import json
    snap = make_snapshot("MSFT", 0, BIDS, ASKS)
    p = _partial_with(tmp_path, HEADER + json.dumps(event_to_dict(snap)) + "\n")
    (tmp_path / "MSFT.jsonl.gz.recovering").write_bytes(b"junk")
    final = recover_partial(str(p))
    assert list(read_recording(final)[1]) == [snap]


def test_f9_partial_is_created_exclusively(tmp_path, monkeypatch):
    snap = make_snapshot("MSFT", 0, BIDS, ASKS, exchange_ns=BASE_NS)
    first = Recorder(str(tmp_path), "mock", RunMode.MOCK, True, PriceScale())
    first.write(snap)
    monkeypatch.setattr(os.path, "exists", lambda _p: False)  # lose the race on the existence check
    second = Recorder(str(tmp_path), "mock", RunMode.MOCK, True, PriceScale())
    with pytest.raises(RecordingError):
        second.write(snap)
    monkeypatch.undo()
    first.close()
    assert len(list(read_recording(glob.glob(str(tmp_path / "*" / "MSFT.jsonl.gz"))[0])[1])) == 1


def test_f9_publish_never_overwrites(tmp_path):
    snap = make_snapshot("MSFT", 0, BIDS, ASKS, exchange_ns=BASE_NS)
    rec = Recorder(str(tmp_path), "mock", RunMode.MOCK, True, PriceScale())
    rec.write(snap)
    final = glob.glob(str(tmp_path / "*" / "MSFT.jsonl.gz.partial"))[0][: -len(".partial")]
    with open(final, "wb") as f:
        f.write(b"someone else's file")
    with pytest.raises(RecordingError):
        rec.close()
    with open(final, "rb") as f:
        assert f.read() == b"someone else's file"
    assert os.path.exists(final + ".partial")


# --- F10: recording failures and late events ------------------------------------

class BrokenDisk(Recorder):
    def write(self, event):
        raise RecordingError("disk full")


def test_f10_recording_failure_stops_without_reconnect(tmp_path):
    cfg = Level2Config(enabled=True, symbols=("AAA",))
    rec = BrokenDisk(str(tmp_path), "mock", RunMode.MOCK, True, PriceScale())
    with pytest.raises(RecordingError):
        service(lambda: MockMarketDataProvider(seed=1, n_events=10), cfg, recorder=rec)


def test_f10_oserror_on_write_becomes_recording_error(tmp_path):
    rec = Recorder(str(tmp_path), "mock", RunMode.MOCK, True, PriceScale())
    rec.write(make_snapshot("MSFT", 0, BIDS, ASKS, exchange_ns=BASE_NS))

    class Full:
        def write(self, _):
            raise OSError(28, "No space left on device")

    rec._open["MSFT"].handle = Full()
    with pytest.raises(RecordingError, match="No space"):
        rec.write(make_update("MSFT", 1, Side.BID, "100.01", 1, exchange_ns=BASE_NS + 1))


def test_f10_abort_keeps_partials_unpublished(tmp_path):
    rec = Recorder(str(tmp_path), "mock", RunMode.MOCK, True, PriceScale())
    rec.write(make_snapshot("MSFT", 0, BIDS, ASKS, exchange_ns=BASE_NS))
    rec.abort()
    assert glob.glob(str(tmp_path / "*" / "*.partial"))
    assert not glob.glob(str(tmp_path / "*" / "*.jsonl.gz"))


def test_f10_late_previous_day_event_does_not_close_new_day(tmp_path):
    day1 = BASE_NS
    day2 = BASE_NS + 86_400_000_000_000
    rec = Recorder(str(tmp_path), "mock", RunMode.MOCK, True, PriceScale())
    rec.write(make_snapshot("MSFT", 0, BIDS, ASKS, exchange_ns=day2))
    assert rec.write(make_update("MSFT", 1, Side.BID, "100.01", 1, exchange_ns=day1)) is True
    assert rec.late_dropped == {"MSFT": 1}
    rec.write(make_update("MSFT", 2, Side.BID, "100.02", 1, exchange_ns=day2 + 1))
    rec.close()
    [path] = glob.glob(str(tmp_path / "*" / "MSFT.jsonl.gz"))
    assert len(list(read_recording(path)[1])) == 2


# --- F11: replay keeps recorded order ---------------------------------------

def test_f11_replay_keeps_file_order_for_out_of_order_event_times(tmp_path):
    t = BASE_NS
    events = [
        make_snapshot("AAA", 100, BIDS, ASKS, exchange_ns=t + 100, received_ns=t + 1),
        make_update("AAA", 102, Side.BID, "100.02", 7, exchange_ns=t + 103, received_ns=t + 2),
        make_snapshot("AAA", 101, [("100.01", 4)], ASKS, exchange_ns=t + 102, received_ns=t + 3, is_resync=True),
    ]
    paths = write_recording(tmp_path, events)

    async def go():
        sleeps = []

        async def fake(s):
            sleeps.append(s)

        p = ReplayProvider(paths, speed=1.0, clock=VirtualClock(), sleep=fake)
        await p.connect()
        await p.subscribe(["AAA"], 10)
        return [e async for e in p.events()], sleeps

    got, sleeps = asyncio.run(go())
    assert [e.time.sequence for e in got] == [100, 102, 101]
    assert abs(sum(sleeps) - 2e-9) < 1e-15


# --- F12: buffer age is also checked when the snapshot arrives -------------------

def test_f12_snapshot_after_buffer_expired_resubscribes():
    s = Sequencer(100, 5)
    s.process(make_snapshot("AAA", 1, BIDS, ASKS, received_ns=0))
    s.process(make_update("AAA", 3, Side.BID, "100.01", 1, received_ns=0))
    out = s.process(make_snapshot("AAA", 2, BIDS, ASKS, received_ns=6_000_000, is_resync=True))
    assert out.resubscribe_symbols == frozenset({"AAA"})


# --- F13: contradictory simulated flags --------------------------------------

def test_f13_reader_rejects_contradictory_simulated_flag(tmp_path):
    real_meta = make_meta(simulated=False)
    paths = write_recording(tmp_path, [make_snapshot("AAA", 0, BIDS, ASKS, meta=real_meta)], simulated=True)
    with pytest.raises(RecordingError, match="simulated"):
        list(read_recording(paths[0])[1])


# --- F14: stronger replay check: every intermediate book matches ---------------

def test_f14_replay_matches_live_after_every_event(tmp_path):
    cfg = Level2Config(enabled=True, symbols=("AAA", "BBB"))
    faults = MockFaults(drop_sequences=frozenset({15, 40}), duplicate_sequences=frozenset({30}))

    class Recording(BookTracker):
        def __init__(self, c):
            super().__init__(c)
            self.trace = []

        def on_event(self, e):
            out = super().on_event(e)
            self.trace.append((e.symbol, self.book(e.symbol).state_key()))
            return out

    rec = Recorder(str(tmp_path), "mock", RunMode.MOCK, True, PriceScale())
    _, live = service(lambda: MockMarketDataProvider(seed=5, n_events=300, faults=faults), cfg,
                      recorder=rec, tracker=Recording(cfg))
    rec.close()
    paths = sorted(glob.glob(os.path.join(str(tmp_path), "*", "*.jsonl.gz")))
    _, replayed = service(lambda: ReplayProvider(paths, speed=None, clock=VirtualClock()), cfg,
                          tracker=Recording(cfg))
    assert replayed.trace == live.trace


def test_f14_periodic_flush_makes_crash_recoverable(tmp_path):
    rec = Recorder(str(tmp_path), "mock", RunMode.MOCK, True, PriceScale(), flush_every=10)
    rec.write(make_snapshot("MSFT", 0, BIDS, ASKS, exchange_ns=BASE_NS))
    for i in range(1, 20):
        rec.write(make_update("MSFT", i, Side.BID, "100.01", i, exchange_ns=BASE_NS + i))
    [partial] = glob.glob(str(tmp_path / "*" / "*.partial"))
    crash = tmp_path / "crash"
    crash.mkdir()
    import shutil
    copy = crash / os.path.basename(partial)
    shutil.copy(partial, copy)
    assert len(list(read_recording(recover_partial(str(copy)))[1])) >= 10
