"""Regression tests for round-2 review findings (docs/team/level2-m1/review.md, second section)."""
import asyncio
import errno
import glob
import gzip
import json
import os
import signal
import subprocess
import sys
import time
from decimal import Decimal
from pathlib import Path

import pytest

from l2helpers import BASE_NS, make_meta, make_snapshot, make_update
from level2.config import Level2Config
from level2.models import PriceScale, QualityStatus, RunMode, SequenceScope, Side, event_to_dict
from level2.providers.mock import MockFaults, MockMarketDataProvider
from level2.providers.replay import ReplayProvider, VirtualClock
from level2.recorder import Recorder, RecordingError, recover_partial
from level2.sequencer import Sequencer
from level2.service import ReconnectPolicy, run_service
from level2.tracker import BookTracker

BIDS = [("100.00", 5)]
ASKS = [("100.05", 5)]
CH = make_meta(sequence_scope=SequenceScope.PER_CHANNEL)
NONE_META = make_meta(sequence_scope=SequenceScope.NONE)
REPO = Path(__file__).resolve().parents[2]


async def no_sleep(_s):
    return None


def run(factory, cfg, tracker=None, policy=ReconnectPolicy(1, 10, 1000)):
    tracker = tracker or BookTracker(cfg)

    async def go():
        return await run_service(factory, cfg, tracker, None, policy, asyncio.Event(), sleep=no_sleep)

    return asyncio.run(asyncio.wait_for(go(), timeout=5)), tracker


def _resumed_with_b_ahead():
    s = Sequencer(100, 5000)
    s.process(make_snapshot("AAA", 99, BIDS, ASKS, meta=CH))
    s.process(make_snapshot("BBB", 99, BIDS, ASKS, meta=CH))
    s.process(make_update("BBB", 102, Side.BID, "100.01", 1, meta=CH))
    s.process(make_snapshot("AAA", 102, BIDS, ASKS, meta=CH, is_resync=True))
    s.process(make_snapshot("BBB", 105, BIDS, ASKS, meta=CH, is_resync=True))
    return s


# R2-1a: continuity of 103..105 is still proven after resuming at 102
def test_r1_gap_between_snapshots_is_still_detected():
    s = _resumed_with_b_ahead()
    s.process(make_update("AAA", 103, Side.BID, "100.02", 1, meta=CH))
    out = s.process(make_update("AAA", 105, Side.BID, "100.03", 1, meta=CH))  # 104 missing
    assert out.resync_symbols == frozenset({"AAA", "BBB"})


# R2-1b: a symbol joining keeps the other symbols' snapshot coverage
def test_r1_joining_symbol_keeps_existing_coverage():
    s = _resumed_with_b_ahead()
    s.process(make_snapshot("CCC", 102, BIDS, ASKS, meta=CH))
    assert not s.is_resyncing("BBB")
    out = s.process(make_update("BBB", 103, Side.BID, "100.09", 1, meta=CH))
    assert out.apply == () and out.dropped == "covered_by_snapshot"


# R2-2: snapshots that are always invalid do not recurse forever
def test_r2_always_invalid_snapshot_gives_up_without_recursion():
    cfg = Level2Config(enabled=True, symbols=("AAA",), price_tick=Decimal("0.05"))
    stats, tracker = run(lambda: MockMarketDataProvider(seed=1, n_events=50), cfg)
    assert tracker.quality("AAA", 0).status is QualityStatus.UNAVAILABLE
    assert stats.snapshot_requests_abandoned == {"AAA": 1}


# R2-3: epoch is checked per domain before the no-sequence shortcut
def test_r3_recorded_epochs_without_sequence():
    t = BookTracker(Level2Config(price_tick=Decimal("0.01")))
    t.on_event(make_snapshot("AAA", None, [("100.00", 2)], ASKS, meta=NONE_META, epoch=1))
    t.on_event(make_update("AAA", None, Side.BID, "100.00", 4, meta=NONE_META, epoch=0))
    assert t.book("AAA").best_bid().size == 2
    assert t.quality("AAA", 0).stale_epoch_dropped == 1


# R2-6: each provider instance is closed exactly once
def test_r6_provider_closed_once_per_connection():
    closes = []

    class Counting(MockMarketDataProvider):
        async def close(self):
            closes.append(id(self))

    made = []

    def factory():
        p = Counting(seed=1, n_events=60, faults=MockFaults(disconnect_after=10) if not made else MockFaults())
        made.append(p)
        return p

    run(factory, Level2Config(enabled=True, symbols=("AAA",)))
    assert [closes.count(id(p)) for p in made] == [1, 1]


# R2-9: recovery never touches another recovery's temp file
def test_r9_recovery_leaves_other_temp_files_alone(tmp_path):
    header = ('{"kind":"header","format_version":1,"provider":"mock","symbol":"MSFT","day":"2025-12-23",'
              '"price_tick":"0.0001","run_mode":"mock","simulated":true}\n')
    snap = make_snapshot("MSFT", 0, BIDS, ASKS)
    partial = tmp_path / "MSFT.jsonl.gz.partial"
    with gzip.open(partial, "wt") as f:
        f.write(header + json.dumps(event_to_dict(snap)) + "\n")
    other = tmp_path / "MSFT.jsonl.gz.recovering"
    other.write_bytes(b"another process is writing this")
    recover_partial(str(partial))
    assert other.read_bytes() == b"another process is writing this"
    assert not [p for p in os.listdir(tmp_path) if "recovering" in p and p != other.name]


# R2-10a: any publish failure is a recording error, not a feed error
def test_r10_publish_oserror_is_recording_error(tmp_path, monkeypatch):
    rec = Recorder(str(tmp_path), "mock", RunMode.MOCK, True, PriceScale())
    rec.write(make_snapshot("MSFT", 0, BIDS, ASKS, exchange_ns=BASE_NS))

    def no_space(_src, _dst):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "link", no_space)
    with pytest.raises(RecordingError, match="No space"):
        rec.close()


# R2-10b: Ctrl+C stops the CLI cleanly and publishes recordings
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_r10_sigint_publishes_recordings(tmp_path):
    cfg = tmp_path / "c.yaml"
    rec = tmp_path / "rec"
    cfg.write_text(f"level2:\n  enabled: true\n  symbols: [AAA]\n  record:\n    enabled: true\n    path: {rec}\n")
    proc = subprocess.Popen([sys.executable, "-m", "level2.service", "--config", str(cfg)], cwd=REPO,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = time.time() + 10
    while not glob.glob(str(rec / "*" / "*.partial")) and time.time() < deadline:
        time.sleep(0.05)
    time.sleep(0.2)
    proc.send_signal(signal.SIGINT)
    _, err = proc.communicate(timeout=10)
    assert proc.returncode == 0, err.decode()[-2000:]
    assert glob.glob(str(rec / "*" / "AAA.jsonl.gz"))
    assert not glob.glob(str(rec / "*" / "*.partial"))


# R2-11: per-channel recordings in several files cannot be merged reliably: refuse
def test_r11_replay_refuses_multi_file_per_channel(tmp_path):
    with Recorder(str(tmp_path), "mock", RunMode.MOCK, True, PriceScale()) as rec:
        rec.write(make_snapshot("AAA", 0, BIDS, ASKS, meta=CH))
        rec.write(make_snapshot("BBB", 0, BIDS, ASKS, meta=CH))
    paths = sorted(glob.glob(os.path.join(str(tmp_path), "*", "*.jsonl.gz")))

    async def go():
        await ReplayProvider(paths, speed=None, clock=VirtualClock()).connect()

    with pytest.raises(ValueError, match="per_channel"):
        asyncio.run(go())


# R2-14: events after a reconnect really carry the new epoch, and connections differ
def test_r14_events_after_reconnect_carry_new_epoch():
    seen = []

    class Watching(BookTracker):
        def on_event(self, e):
            seen.append(e.time.connection_epoch)
            return super().on_event(e)

    made = []

    def factory():
        n = len(made)
        p = MockMarketDataProvider(seed=100 + n, n_events=80,
                                   faults=MockFaults(disconnect_after=10) if n == 0 else MockFaults())
        made.append(p)
        return p

    cfg = Level2Config(enabled=True, symbols=("AAA",))
    stats, tracker = run(factory, cfg, tracker=Watching(cfg))
    assert seen[:10] == [0] * 10 and set(seen[10:]) == {1}
    assert tracker.quality("AAA", 0).stale_epoch_dropped == 0
