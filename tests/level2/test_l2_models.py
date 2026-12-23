import json
from decimal import Decimal

import pytest

from l2helpers import make_snapshot, make_trade, make_update
from level2.models import (
    EventTime,
    PriceAlignmentError,
    PriceScale,
    Side,
    UpdateAction,
    event_from_dict,
    event_to_dict,
)


def test_price_scale_round_trip():
    scale = PriceScale()
    assert scale.to_ticks(Decimal("101.2345")) == 1012345
    assert scale.to_price(1012345) == Decimal("101.2345")


def test_price_scale_rejects_misaligned():
    with pytest.raises(PriceAlignmentError):
        PriceScale(Decimal("0.01")).to_ticks(Decimal("101.005"))


def test_event_time_prefers_exchange_ns():
    assert EventTime(received_ns=5, exchange_ns=3).event_ns == 3
    assert EventTime(received_ns=5).event_ns == 5


EVENTS = {
    "snapshot": make_snapshot("MSFT", 1, [("100.01", 5), ("100.00", 3)], [("100.02", 4)], exchange_ns=7),
    "resync_snapshot": make_snapshot("MSFT", 9, [("100.01", 5)], [("100.02", 4)], is_resync=True),
    "update": make_update("MSFT", 2, Side.ASK, "100.03", 0, UpdateAction.DELETE, epoch=2),
    "trade": make_trade("MSFT", 3, "100.02", 100, Side.BID),
}


@pytest.mark.parametrize("kind", sorted(EVENTS))
def test_event_round_trip(kind):
    event = EVENTS[kind]
    d = event_to_dict(event)
    assert d["kind"] == kind
    assert event_from_dict(json.loads(json.dumps(d))) == event


def test_trade_without_aggressor_round_trips():
    trade = make_trade("TSLA", 4, "250.5", 10, aggressor=None)
    assert event_from_dict(json.loads(json.dumps(event_to_dict(trade)))) == trade
