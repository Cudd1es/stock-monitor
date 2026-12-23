"""Builders for level2 test events."""
from __future__ import annotations

from decimal import Decimal
from typing import Iterable, Tuple

from level2.models import (
    BookSnapshot,
    BookUpdate,
    EventTime,
    Granularity,
    PriceLevel,
    SequenceScope,
    Side,
    SourceMeta,
    Trade,
    UpdateAction,
)

BASE_NS = 1_766_500_000_000_000_000  # 2025-12-23 ~14:26 UTC, a US trading day


def make_meta(**overrides) -> SourceMeta:
    fields = dict(
        provider="test",
        dataset="test",
        venue="XNAS",
        channel="c1",
        granularity=Granularity.MBP,
        sequence_scope=SequenceScope.PER_SYMBOL,
        simulated=True,
    )
    fields.update(overrides)
    return SourceMeta(**fields)


def _time(seq, received_ns=None, exchange_ns=None, epoch=0) -> EventTime:
    ns = BASE_NS + (seq or 0) * 1_000_000 if received_ns is None else received_ns
    return EventTime(received_ns=ns, exchange_ns=exchange_ns, sequence=seq, connection_epoch=epoch)


def _levels(pairs: Iterable[Tuple[str, int]]) -> Tuple[PriceLevel, ...]:
    return tuple(PriceLevel(Decimal(p), s) for p, s in pairs)


def make_snapshot(symbol, seq, bids, asks, *, meta=None, is_resync=False, received_ns=None,
                  exchange_ns=None, epoch=0) -> BookSnapshot:
    return BookSnapshot(
        symbol=symbol,
        time=_time(seq, received_ns, exchange_ns, epoch),
        bids=_levels(bids),
        asks=_levels(asks),
        source=meta or make_meta(),
        is_resync=is_resync,
    )


def make_update(symbol, seq, side, price, size, action=UpdateAction.SET, *, meta=None,
                received_ns=None, exchange_ns=None, epoch=0) -> BookUpdate:
    return BookUpdate(
        symbol=symbol,
        time=_time(seq, received_ns, exchange_ns, epoch),
        side=side,
        action=action,
        price=Decimal(price),
        size=size,
        source=meta or make_meta(),
    )


def make_trade(symbol, seq, price, size, aggressor=Side.BID, *, meta=None, received_ns=None,
               exchange_ns=None, epoch=0) -> Trade:
    return Trade(
        symbol=symbol,
        time=_time(seq, received_ns, exchange_ns, epoch),
        price=Decimal(price),
        size=size,
        aggressor=aggressor,
        source=meta or make_meta(),
    )
