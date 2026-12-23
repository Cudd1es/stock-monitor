import gzip
import os
import shutil
import subprocess
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from l2helpers import make_snapshot, make_trade, make_update
from level2.models import PriceScale, RunMode, Side
from level2.recorder import FORMAT_VERSION, Recorder, RecordingError, read_recording, recover_partial

ET = ZoneInfo("America/New_York")
REPO = Path(__file__).resolve().parents[2]


def ns(y, mo, d, h, mi, s):
    return int(datetime(y, mo, d, h, mi, s, tzinfo=ET).timestamp()) * 1_000_000_000


DAY_NS = ns(2025, 12, 23, 10, 0, 0)


def events(symbol="MSFT", start=DAY_NS):
    return [
        make_snapshot(symbol, 1, [("100.00", 5)], [("100.05", 5)], exchange_ns=start),
        make_update(symbol, 2, Side.BID, "100.01", 3, exchange_ns=start + 1),
        make_trade(symbol, 3, "100.05", 2, exchange_ns=start + 2),
    ]


def recorder(tmp_path):
    return Recorder(str(tmp_path), provider="mock", run_mode=RunMode.MOCK, simulated=True, scale=PriceScale())


def final_path(tmp_path, symbol="MSFT", day="2025-12-23"):
    return tmp_path / day / f"{symbol}.jsonl.gz"


def test_write_then_read_round_trip(tmp_path):
    evs = events()
    with recorder(tmp_path) as rec:
        for e in evs:
            assert rec.write(e) is True
    header, it = read_recording(str(final_path(tmp_path)))
    assert list(it) == evs
    assert header.format_version == FORMAT_VERSION
    assert header.symbol == "MSFT" and header.day == "2025-12-23"
    assert header.price_tick == Decimal("0.0001")
    assert header.run_mode is RunMode.MOCK and header.simulated is True


def test_partial_not_readable_until_closed(tmp_path):
    rec = recorder(tmp_path)
    for e in events():
        rec.write(e)
    final = final_path(tmp_path)
    assert not final.exists()
    partial = Path(str(final) + ".partial")
    assert partial.exists()
    with pytest.raises(RecordingError, match="partial"):
        read_recording(str(partial))
    rec.close()
    assert final.exists() and not partial.exists()


def test_truncated_gzip_raises(tmp_path):
    with recorder(tmp_path) as rec:
        for i, e in enumerate(events() * 1):
            rec.write(e)
        for seq in range(4, 2000):
            rec.write(make_update("MSFT", seq, Side.BID, "100.01", seq, exchange_ns=DAY_NS + seq))
    final = final_path(tmp_path)
    data = final.read_bytes()
    final.write_bytes(data[: len(data) // 2])
    with pytest.raises(RecordingError, match="MSFT.jsonl.gz"):
        _, it = read_recording(str(final))
        list(it)


def test_bad_json_line_reports_line_number(tmp_path):
    p = tmp_path / "x.jsonl.gz"
    with recorder(tmp_path) as rec:
        rec.write(events()[0])
    good = gzip.open(final_path(tmp_path), "rt").read()
    with gzip.open(p, "wt") as f:
        f.write(good + "{not json\n")
    with pytest.raises(RecordingError, match="line 3"):
        list(read_recording(str(p))[1])


def test_unknown_format_version_rejected(tmp_path):
    p = tmp_path / "v.jsonl.gz"
    with gzip.open(p, "wt") as f:
        f.write('{"kind": "header", "format_version": 99}\n')
    with pytest.raises(RecordingError, match="format_version"):
        read_recording(str(p))


def test_recover_partial_keeps_complete_lines(tmp_path):
    rec = recorder(tmp_path)
    evs = events()
    for e in evs:
        rec.write(e)
    rec.flush()
    crashed = tmp_path / "crash"
    crashed.mkdir()
    partial = crashed / "MSFT.jsonl.gz.partial"
    shutil.copy(str(final_path(tmp_path)) + ".partial", partial)  # as if the process died here
    recovered = recover_partial(str(partial))
    assert recovered == str(crashed / "MSFT.jsonl.gz")
    assert not partial.exists()
    assert list(read_recording(recovered)[1]) == evs


def test_cross_day_partitions_start_with_snapshot(tmp_path):
    late = ns(2025, 12, 23, 23, 59, 59)
    early = ns(2025, 12, 24, 0, 0, 1)
    rec = recorder(tmp_path)
    assert rec.write(make_snapshot("MSFT", 1, [("100.00", 5)], [("100.05", 5)], exchange_ns=late))
    assert rec.write(make_update("MSFT", 2, Side.BID, "100.01", 3, exchange_ns=early)) is False
    assert rec.skipped_before_snapshot == {"MSFT": 1}
    assert rec.write(make_snapshot("MSFT", 2, [("100.01", 3)], [("100.05", 5)], exchange_ns=early, is_resync=True))
    rec.close()
    for day in ("2025-12-23", "2025-12-24"):
        header, it = read_recording(str(final_path(tmp_path, day=day)))
        first = next(it)
        assert header.day == day and first.__class__.__name__ == "BookSnapshot"


def test_resync_snapshot_recorded_with_kind(tmp_path):
    with recorder(tmp_path) as rec:
        rec.write(events()[0])
        rec.write(make_snapshot("MSFT", 9, [("100.00", 5)], [("100.05", 5)], exchange_ns=DAY_NS + 9, is_resync=True))
    text = gzip.open(final_path(tmp_path), "rt").read()
    assert '"kind":"resync_snapshot"' in text
    assert list(read_recording(str(final_path(tmp_path)))[1])[-1].is_resync


def test_refuses_to_overwrite_existing_file(tmp_path):
    with recorder(tmp_path) as rec:
        rec.write(events()[0])
    with pytest.raises(RecordingError, match="exists"):
        with recorder(tmp_path) as rec:
            rec.write(events()[0])


def test_default_record_path_is_gitignored():
    code = subprocess.run(["git", "check-ignore", "-q", "state/level2/recordings/2026-12-23/TEST.jsonl.gz"],
                          cwd=REPO).returncode
    assert code == 0
