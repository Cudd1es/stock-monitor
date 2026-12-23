from decimal import Decimal

from l2helpers import make_meta, make_snapshot, make_trade, make_update
from level2.config import Level2Config
from level2.models import QualityStatus, SequenceScope, Side
from level2.tracker import BookTracker

BIDS = [("100.00", 5)]
ASKS = [("100.05", 5)]
CFG = Level2Config(price_tick=Decimal("0.01"), stale_after_ms=3000)
T0 = 1_000_000_000_000


def test_quality_unavailable_before_snapshot():
    t = BookTracker(CFG)
    assert t.quality("AAA", T0).status is QualityStatus.UNAVAILABLE


def test_quality_ok_after_snapshot():
    t = BookTracker(CFG)
    t.on_event(make_snapshot("AAA", 1, BIDS, ASKS, exchange_ns=T0))
    q = t.quality("AAA", T0 + 1_000_000)
    assert q.status is QualityStatus.OK
    assert q.last_valid_book_ns == T0
    assert q.last_event_age_ms == 1.0
    assert q.sequence_mode is SequenceScope.PER_SYMBOL


def test_quality_stale_after_silence():
    t = BookTracker(CFG)
    t.on_event(make_snapshot("AAA", 1, BIDS, ASKS, exchange_ns=T0))
    assert t.quality("AAA", T0 + 10_000_000_000).status is QualityStatus.STALE


def test_quality_stale_when_only_trades_arrive():
    t = BookTracker(CFG)
    t.on_event(make_snapshot("AAA", 1, BIDS, ASKS, exchange_ns=T0))
    t.on_event(make_trade("AAA", 2, "100.05", 1, exchange_ns=T0 + 9_000_000_000))
    assert t.quality("AAA", T0 + 10_000_000_000).status is QualityStatus.STALE


def test_quality_resyncing_during_gap():
    t = BookTracker(CFG)
    t.on_event(make_snapshot("AAA", 1, BIDS, ASKS, exchange_ns=T0))
    out = t.on_event(make_update("AAA", 5, Side.BID, "100.01", 1, exchange_ns=T0))
    assert out.resync_symbols == frozenset({"AAA"})
    q = t.quality("AAA", T0)
    assert q.status is QualityStatus.RESYNCING and q.gaps == 1


def test_quality_degraded_without_sequence():
    t = BookTracker(CFG)
    meta = make_meta(sequence_scope=SequenceScope.NONE)
    t.on_event(make_snapshot("AAA", None, BIDS, ASKS, meta=meta, exchange_ns=T0))
    assert t.quality("AAA", T0).status is QualityStatus.DEGRADED


def test_counters_for_duplicates_and_book_issues():
    t = BookTracker(CFG)
    t.on_event(make_snapshot("AAA", 1, BIDS, ASKS, exchange_ns=T0))
    t.on_event(make_update("AAA", 2, Side.BID, "100.05", 1, exchange_ns=T0))  # locked
    t.on_event(make_update("AAA", 2, Side.BID, "100.05", 1, exchange_ns=T0))  # duplicate
    q = t.quality("AAA", T0)
    assert q.duplicates_dropped == 1
    assert q.crossed_or_locked == 1 and q.book_issues == 1


def test_trades_pass_through_and_do_not_touch_book():
    t = BookTracker(CFG)
    t.on_event(make_snapshot("AAA", 1, BIDS, ASKS))
    before = t.book("AAA").state_key()
    out = t.on_event(make_trade("AAA", 2, "100.05", 3))
    assert [tr.size for tr in out.trades] == [3]
    assert t.book("AAA").state_key() == before
