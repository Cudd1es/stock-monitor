"""Normalized market data models shared by every level2 component.

Prices are Decimal end to end so that conversion to integer ticks is exact.
Sizes are integer share counts.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, Optional, Tuple, Union


class Side(str, Enum):
    BID = "bid"
    ASK = "ask"


class Granularity(str, Enum):
    MBP = "mbp"  # aggregated size per price level
    TOP = "top"  # best bid/ask only


class SequenceScope(str, Enum):
    PER_SYMBOL = "per_symbol"    # each symbol numbers its own events
    PER_CHANNEL = "per_channel"  # symbols on one channel share one sequence
    NONE = "none"                # provider gives no usable sequence numbers


class RunMode(str, Enum):
    LIVE = "live"
    REPLAY = "replay"
    MOCK = "mock"


class UpdateAction(str, Enum):
    SET = "set"        # level size becomes `size` (0 removes the level)
    DELETE = "delete"  # level removed


class QualityStatus(str, Enum):
    OK = "ok"
    DEGRADED = "degraded"
    STALE = "stale"
    RESYNCING = "resyncing"
    UNAVAILABLE = "unavailable"


class PriceAlignmentError(ValueError):
    """A price is not a whole number of ticks for its scale."""


@dataclass(frozen=True)
class PriceScale:
    tick: Decimal = Decimal("0.0001")

    def to_ticks(self, price: Decimal) -> int:
        ratio = Decimal(price) / self.tick
        if ratio != ratio.to_integral_value():
            raise PriceAlignmentError(f"price {price} is not a multiple of tick {self.tick}")
        return int(ratio)

    def to_price(self, ticks: int) -> Decimal:
        return self.tick * ticks


@dataclass(frozen=True)
class SourceMeta:
    provider: str
    dataset: str
    venue: Optional[str]
    channel: str
    granularity: Granularity
    sequence_scope: SequenceScope
    simulated: bool


@dataclass(frozen=True)
class EventTime:
    received_ns: int
    exchange_ns: Optional[int] = None
    sequence: Optional[int] = None
    connection_epoch: int = 0

    @property
    def event_ns(self) -> int:
        return self.exchange_ns if self.exchange_ns is not None else self.received_ns


@dataclass(frozen=True)
class PriceLevel:
    price: Decimal
    size: int
    order_count: Optional[int] = None


@dataclass(frozen=True)
class BookSnapshot:
    symbol: str
    time: EventTime
    bids: Tuple[PriceLevel, ...]  # best first
    asks: Tuple[PriceLevel, ...]  # best first
    source: SourceMeta
    is_resync: bool = False


@dataclass(frozen=True)
class BookUpdate:
    symbol: str
    time: EventTime
    side: Side
    action: UpdateAction
    price: Decimal
    size: int
    source: SourceMeta


@dataclass(frozen=True)
class Trade:
    symbol: str
    time: EventTime
    price: Decimal
    size: int
    aggressor: Optional[Side]  # None when the feed does not say; never guessed here
    source: SourceMeta


MarketEvent = Union[BookSnapshot, BookUpdate, Trade]


# --- serialization -----------------------------------------------------------

def _meta_to_dict(m: SourceMeta) -> Dict[str, Any]:
    return {
        "provider": m.provider,
        "dataset": m.dataset,
        "venue": m.venue,
        "channel": m.channel,
        "granularity": m.granularity.value,
        "sequence_scope": m.sequence_scope.value,
        "simulated": m.simulated,
    }


def _meta_from_dict(d: Dict[str, Any]) -> SourceMeta:
    return SourceMeta(
        provider=d["provider"],
        dataset=d["dataset"],
        venue=d["venue"],
        channel=d["channel"],
        granularity=Granularity(d["granularity"]),
        sequence_scope=SequenceScope(d["sequence_scope"]),
        simulated=bool(d["simulated"]),
    )


def _time_to_dict(t: EventTime) -> Dict[str, Any]:
    return {"received_ns": t.received_ns, "exchange_ns": t.exchange_ns,
            "sequence": t.sequence, "connection_epoch": t.connection_epoch}


def _time_from_dict(d: Dict[str, Any]) -> EventTime:
    return EventTime(received_ns=d["received_ns"], exchange_ns=d["exchange_ns"],
                     sequence=d["sequence"], connection_epoch=d["connection_epoch"])


def _levels_to_list(levels: Tuple[PriceLevel, ...]) -> list:
    return [[str(lv.price), lv.size, lv.order_count] for lv in levels]


def _levels_from_list(items: list) -> Tuple[PriceLevel, ...]:
    return tuple(PriceLevel(Decimal(p), int(s), c) for p, s, c in items)


def event_to_dict(event: MarketEvent) -> Dict[str, Any]:
    base = {"symbol": event.symbol, "time": _time_to_dict(event.time), "source": _meta_to_dict(event.source)}
    if isinstance(event, BookSnapshot):
        base.update(kind="resync_snapshot" if event.is_resync else "snapshot",
                    bids=_levels_to_list(event.bids), asks=_levels_to_list(event.asks))
    elif isinstance(event, BookUpdate):
        base.update(kind="update", side=event.side.value, action=event.action.value,
                    price=str(event.price), size=event.size)
    elif isinstance(event, Trade):
        base.update(kind="trade", price=str(event.price), size=event.size,
                    aggressor=event.aggressor.value if event.aggressor else None)
    else:
        raise TypeError(f"not a market event: {event!r}")
    return base


def event_from_dict(d: Dict[str, Any]) -> MarketEvent:
    kind = d["kind"]
    symbol, time, source = d["symbol"], _time_from_dict(d["time"]), _meta_from_dict(d["source"])
    if kind in ("snapshot", "resync_snapshot"):
        return BookSnapshot(symbol=symbol, time=time, bids=_levels_from_list(d["bids"]),
                            asks=_levels_from_list(d["asks"]), source=source,
                            is_resync=kind == "resync_snapshot")
    if kind == "update":
        return BookUpdate(symbol=symbol, time=time, side=Side(d["side"]), action=UpdateAction(d["action"]),
                          price=Decimal(d["price"]), size=int(d["size"]), source=source)
    if kind == "trade":
        aggressor = Side(d["aggressor"]) if d["aggressor"] is not None else None
        return Trade(symbol=symbol, time=time, price=Decimal(d["price"]), size=int(d["size"]),
                     aggressor=aggressor, source=source)
    raise ValueError(f"unknown event kind {kind!r}")


@dataclass(frozen=True)
class DataQuality:
    status: QualityStatus
    last_valid_book_ns: Optional[int]
    last_event_age_ms: Optional[float]
    gaps: int
    duplicates_dropped: int
    stale_epoch_dropped: int
    book_issues: int
    crossed_or_locked: int
    sequence_mode: SequenceScope
    notes: Tuple[str, ...] = ()
