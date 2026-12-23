import random
from decimal import Decimal

from l2helpers import make_snapshot, make_update
from level2.book import BookIssue, OrderBook
from level2.models import PriceScale, Side, UpdateAction


def book_with(bids, asks, tick="0.01", symbol="MSFT"):
    book = OrderBook(symbol, PriceScale(Decimal(tick)))
    assert book.apply_snapshot(make_snapshot(symbol, 1, bids, asks)) == []
    return book


def test_snapshot_then_levels_sorted():
    book = book_with([("100.00", 5), ("100.02", 3)], [("100.05", 1), ("100.03", 2)])
    assert [lv.price for lv in book.levels(Side.BID)] == [Decimal("100.02"), Decimal("100.00")]
    assert [lv.price for lv in book.levels(Side.ASK)] == [Decimal("100.03"), Decimal("100.05")]
    assert book.best_bid().size == 3
    assert book.best_ask().size == 2
    assert len(book.levels(Side.BID, 1)) == 1


def test_set_and_delete_update():
    book = book_with([("100.00", 5)], [("100.05", 1)])
    assert book.apply_update(make_update("MSFT", 2, Side.BID, "100.01", 7)) == []
    assert book.best_bid().price == Decimal("100.01")
    assert book.apply_update(make_update("MSFT", 3, Side.BID, "100.01", 0, UpdateAction.DELETE)) == []
    assert book.best_bid().price == Decimal("100.00")


def test_zero_size_set_removes_level():
    book = book_with([("100.00", 5), ("99.99", 2)], [("100.05", 1)])
    book.apply_update(make_update("MSFT", 2, Side.BID, "100.00", 0))
    assert book.best_bid().price == Decimal("99.99")


def test_delete_missing_level_is_counted():
    book = book_with([("100.00", 5)], [("100.05", 1)])
    before = book.state_key()
    issues = book.apply_update(make_update("MSFT", 2, Side.ASK, "100.09", 0, UpdateAction.DELETE))
    assert issues == [BookIssue.DELETE_MISSING_LEVEL]
    assert book.state_key() == before


def test_misaligned_price_rejected():
    book = book_with([("100.00", 5)], [("100.05", 1)])
    before = book.state_key()
    assert book.apply_update(make_update("MSFT", 2, Side.BID, "100.005", 3)) == [BookIssue.MISALIGNED_PRICE]
    assert book.state_key() == before


def test_negative_size_rejected():
    book = book_with([("100.00", 5)], [("100.05", 1)])
    before = book.state_key()
    assert book.apply_update(make_update("MSFT", 2, Side.BID, "100.00", -1)) == [BookIssue.NEGATIVE_SIZE]
    assert book.state_key() == before


def test_distinct_subpenny_levels_not_merged():
    book = book_with([("0.5001", 10), ("0.5002", 20)], [("0.5010", 5)], tick="0.0001")
    assert len(book.levels(Side.BID)) == 2


def test_crossed_and_locked_reported():
    book = book_with([("100.00", 5)], [("100.05", 1)])
    assert book.apply_update(make_update("MSFT", 2, Side.BID, "100.05", 1)) == [BookIssue.LOCKED]
    assert book.apply_update(make_update("MSFT", 3, Side.BID, "100.06", 1)) == [BookIssue.CROSSED]
    assert book.best_bid().price == Decimal("100.06")  # state kept


def test_last_valid_book_ns_only_advances_on_clean_apply():
    book = OrderBook("MSFT", PriceScale(Decimal("0.01")))
    assert book.last_valid_book_ns is None
    book.apply_snapshot(make_snapshot("MSFT", 1, [("100.00", 5)], [("100.05", 1)], exchange_ns=10))
    assert book.last_valid_book_ns == 10
    book.apply_update(make_update("MSFT", 2, Side.BID, "100.005", 3, exchange_ns=20))
    assert book.last_valid_book_ns == 10
    book.apply_update(make_update("MSFT", 3, Side.BID, "100.01", 3, exchange_ns=30))
    assert book.last_valid_book_ns == 30


def test_matches_independent_reference():
    rng = random.Random(7)
    book = book_with([("100.00", 5)], [("100.10", 5)])
    ref = {Side.BID: {Decimal("100.00"): 5}, Side.ASK: {Decimal("100.10"): 5}}
    for seq in range(2, 202):
        side = rng.choice([Side.BID, Side.ASK])
        cents = rng.randint(0, 9) if side is Side.BID else rng.randint(10, 19)
        price = Decimal("100.00") + Decimal(cents) / 100
        size = rng.choice([0, 0, rng.randint(1, 500)])
        book.apply_update(make_update("MSFT", seq, side, str(price), size))
        if size == 0:
            ref[side].pop(price, None)
        else:
            ref[side][price] = size
    for side, reverse in ((Side.BID, True), (Side.ASK, False)):
        expected = sorted(ref[side].items(), reverse=reverse)
        assert [(lv.price, lv.size) for lv in book.levels(side)] == expected
