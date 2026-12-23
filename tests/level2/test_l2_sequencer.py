from decimal import Decimal

from l2helpers import make_meta, make_snapshot, make_trade, make_update
from level2.book import OrderBook
from level2.config import Level2Config
from level2.models import PriceScale, SequenceScope, Side
from level2.sequencer import Sequencer
from level2.tracker import BookTracker

BIDS = [("100.00", 5)]
ASKS = [("100.05", 5)]


def seq_of(outcome):
    return [e.time.sequence for e in outcome.apply]


def fresh(max_events=100, max_ms=5000):
    return Sequencer(buffer_max_events=max_events, buffer_max_ms=max_ms)


def test_in_order_events_pass_through():
    s = fresh()
    assert seq_of(s.process(make_snapshot("AAA", 1, BIDS, ASKS))) == [1]
    assert seq_of(s.process(make_update("AAA", 2, Side.BID, "100.01", 3))) == [2]
    assert seq_of(s.process(make_trade("AAA", 3, "100.05", 1))) == [3]
    assert not s.is_resyncing("AAA")


def test_duplicate_dropped():
    s = fresh()
    s.process(make_snapshot("AAA", 1, BIDS, ASKS))
    s.process(make_update("AAA", 2, Side.BID, "100.01", 3))
    out = s.process(make_update("AAA", 2, Side.BID, "100.01", 3))
    assert out.apply == () and out.dropped == "duplicate"


def test_resync_snapshot_100_102_103():
    s = fresh()
    s.process(make_snapshot("AAA", 100, BIDS, ASKS))
    gap = s.process(make_update("AAA", 102, Side.BID, "100.02", 7))
    assert gap.apply == () and gap.resync_symbols == frozenset({"AAA"})
    assert s.is_resyncing("AAA")
    buffered = s.process(make_update("AAA", 103, Side.ASK, "100.04", 2))
    assert buffered.apply == () and buffered.dropped == "buffered"
    out = s.process(make_snapshot("AAA", 102, [("100.02", 7), ("100.00", 5)], ASKS, is_resync=True))
    assert seq_of(out) == [102, 103]
    assert out.resubscribe_symbols == frozenset()
    assert not s.is_resyncing("AAA")
    assert seq_of(s.process(make_update("AAA", 104, Side.BID, "100.01", 1))) == [104]


def test_resync_100_102_103_book_matches_ground_truth():
    cfg = Level2Config(price_tick=Decimal("0.01"))
    tracker = BookTracker(cfg)
    tracker.on_event(make_snapshot("AAA", 100, BIDS, ASKS))
    tracker.on_event(make_update("AAA", 102, Side.BID, "100.02", 7))
    tracker.on_event(make_update("AAA", 103, Side.ASK, "100.04", 2))
    truth_at_102 = make_snapshot("AAA", 102, [("100.02", 7), ("100.01", 4), ("100.00", 5)], ASKS, is_resync=True)
    tracker.on_event(truth_at_102)
    truth = OrderBook("AAA", PriceScale(Decimal("0.01")))
    truth.apply_snapshot(truth_at_102)
    truth.apply_update(make_update("AAA", 103, Side.ASK, "100.04", 2))
    assert tracker.book("AAA").state_key() == truth.state_key()


def test_resync_snapshot_with_internal_gap_resubscribes():
    s = fresh()
    s.process(make_snapshot("AAA", 100, BIDS, ASKS))
    s.process(make_update("AAA", 103, Side.BID, "100.02", 7))
    s.process(make_update("AAA", 105, Side.BID, "100.03", 7))
    out = s.process(make_snapshot("AAA", 102, BIDS, ASKS, is_resync=True))
    assert out.resubscribe_symbols == frozenset({"AAA"})
    assert s.is_resyncing("AAA")


def test_trades_during_resync_are_not_lost():
    s = fresh()
    s.process(make_snapshot("AAA", 100, BIDS, ASKS))
    s.process(make_update("AAA", 102, Side.BID, "100.02", 7))
    out = s.process(make_trade("AAA", 103, "100.05", 10))
    assert seq_of(out) == [103]
    done = s.process(make_snapshot("AAA", 102, BIDS, ASKS, is_resync=True))
    assert seq_of(done) == [102]  # the trade was already delivered once


def test_per_symbol_sequences_are_independent():
    s = fresh()
    for sym in ("AAA", "BBB"):
        s.process(make_snapshot(sym, 1, BIDS, ASKS))
    for n in (2, 3):
        for sym in ("AAA", "BBB"):
            out = s.process(make_update(sym, n, Side.BID, "100.01", n))
            assert seq_of(out) == [n] and out.dropped is None
    assert not s.is_resyncing("AAA") and not s.is_resyncing("BBB")


def test_per_channel_gap_pauses_whole_domain():
    meta = make_meta(sequence_scope=SequenceScope.PER_CHANNEL)
    s = fresh()
    s.process(make_snapshot("AAA", 99, BIDS, ASKS, meta=meta))
    s.process(make_snapshot("BBB", 99, BIDS, ASKS, meta=meta))
    s.process(make_update("AAA", 100, Side.BID, "100.01", 1, meta=meta))
    out = s.process(make_update("BBB", 102, Side.BID, "100.01", 1, meta=meta))
    assert out.resync_symbols == frozenset({"AAA", "BBB"})
    assert s.is_resyncing("AAA") and s.is_resyncing("BBB")


def test_per_channel_resync_completes_after_every_symbol_snapshot():
    meta = make_meta(sequence_scope=SequenceScope.PER_CHANNEL)
    s = fresh()
    s.process(make_snapshot("AAA", 99, BIDS, ASKS, meta=meta))
    s.process(make_snapshot("BBB", 99, BIDS, ASKS, meta=meta))
    s.process(make_update("BBB", 102, Side.BID, "100.01", 1, meta=meta))
    s.process(make_update("AAA", 103, Side.BID, "100.02", 1, meta=meta))
    first = s.process(make_snapshot("AAA", 101, BIDS, ASKS, meta=meta, is_resync=True))
    assert seq_of(first) == [101] and s.is_resyncing("BBB")
    second = s.process(make_snapshot("BBB", 102, BIDS, ASKS, meta=meta, is_resync=True))
    assert seq_of(second) == [102, 103]  # BBB snapshot, then AAA's buffered 103 (102 is in BBB's snapshot)
    assert not s.is_resyncing("AAA") and not s.is_resyncing("BBB")


def test_stale_epoch_dropped():
    s = fresh()
    s.process(make_snapshot("AAA", 1, BIDS, ASKS, epoch=1))
    out = s.process(make_update("AAA", 2, Side.BID, "100.01", 1, epoch=0))
    assert out.apply == () and out.dropped == "stale_epoch"


def test_new_epoch_forces_resync():
    s = fresh()
    s.process(make_snapshot("AAA", 50, BIDS, ASKS, epoch=0))
    out = s.process(make_update("AAA", 1, Side.BID, "100.01", 1, epoch=1))
    assert out.apply == () and out.resync_symbols == frozenset({"AAA"})
    done = s.process(make_snapshot("AAA", 1, BIDS, ASKS, epoch=1, is_resync=True))
    assert seq_of(done) == [1] and not s.is_resyncing("AAA")


def test_new_epoch_snapshot_resolves_immediately():
    s = fresh()
    s.process(make_snapshot("AAA", 50, BIDS, ASKS, epoch=0))
    out = s.process(make_snapshot("AAA", 1, BIDS, ASKS, epoch=1))
    assert seq_of(out) == [1] and out.resync_symbols == frozenset()


def test_buffer_overflow_resubscribes():
    s = fresh(max_events=3)
    s.process(make_snapshot("AAA", 1, BIDS, ASKS))
    outs = [s.process(make_update("AAA", n, Side.BID, "100.01", 1)) for n in (3, 4, 5, 6)]
    assert outs[-1].resubscribe_symbols == frozenset({"AAA"})
    assert s.is_resyncing("AAA")


def test_buffer_age_overflow_resubscribes():
    s = fresh(max_ms=5)
    s.process(make_snapshot("AAA", 1, BIDS, ASKS))
    s.process(make_update("AAA", 3, Side.BID, "100.01", 1, received_ns=0))
    out = s.process(make_update("AAA", 4, Side.BID, "100.01", 1, received_ns=6_000_000))
    assert out.resubscribe_symbols == frozenset({"AAA"})


def test_no_sequence_scope_passes_through():
    meta = make_meta(sequence_scope=SequenceScope.NONE)
    s = fresh()
    s.process(make_snapshot("AAA", None, BIDS, ASKS, meta=meta))
    out = s.process(make_update("AAA", None, Side.BID, "100.01", 1, meta=meta))
    assert len(out.apply) == 1
    again = s.process(make_update("AAA", None, Side.BID, "100.01", 1, meta=meta))
    assert len(again.apply) == 1  # cannot detect duplicates without sequences
