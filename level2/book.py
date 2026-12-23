"""Market-by-price order book keyed by integer ticks.

Invalid updates (misaligned price, negative size, deleting a missing level)
leave the book unchanged and are reported as issues. Crossed or locked books
are reported but kept, because the next update usually fixes them.
"""
from __future__ import annotations

from enum import Enum
from typing import Dict, List, Optional, Tuple

from level2.models import (
    BookSnapshot,
    BookUpdate,
    PriceAlignmentError,
    PriceLevel,
    PriceScale,
    Side,
    UpdateAction,
)


class BookIssue(str, Enum):
    MISALIGNED_PRICE = "misaligned_price"
    DELETE_MISSING_LEVEL = "delete_missing_level"
    NEGATIVE_SIZE = "negative_size"
    CROSSED = "crossed"
    LOCKED = "locked"


class OrderBook:
    def __init__(self, symbol: str, scale: PriceScale, max_depth: int = 10):
        self.symbol = symbol
        self.scale = scale
        self.max_depth = max_depth
        self._sides: Dict[Side, Dict[int, int]] = {Side.BID: {}, Side.ASK: {}}
        self.last_valid_book_ns: Optional[int] = None

    def check_snapshot(self, snap: BookSnapshot) -> List[BookIssue]:
        """Issues that make apply_snapshot reject the whole snapshot."""
        for levels in (snap.bids, snap.asks):
            for lv in levels:
                if lv.size < 0:
                    return [BookIssue.NEGATIVE_SIZE]
                try:
                    self.scale.to_ticks(lv.price)
                except PriceAlignmentError:
                    return [BookIssue.MISALIGNED_PRICE]
        return []

    def apply_snapshot(self, snap: BookSnapshot) -> List[BookIssue]:
        rejected = self.check_snapshot(snap)
        if rejected:
            return rejected
        new: Dict[Side, Dict[int, int]] = {Side.BID: {}, Side.ASK: {}}
        for side, levels in ((Side.BID, snap.bids), (Side.ASK, snap.asks)):
            for lv in levels:
                if lv.size > 0:
                    new[side][self.scale.to_ticks(lv.price)] = lv.size
        self._sides = new
        return self._finish(snap.time.event_ns)

    def apply_update(self, upd: BookUpdate) -> List[BookIssue]:
        if upd.size < 0:
            return [BookIssue.NEGATIVE_SIZE]
        try:
            ticks = self.scale.to_ticks(upd.price)
        except PriceAlignmentError:
            return [BookIssue.MISALIGNED_PRICE]
        levels = self._sides[upd.side]
        if upd.action is UpdateAction.DELETE or upd.size == 0:
            if ticks not in levels:
                return [BookIssue.DELETE_MISSING_LEVEL]
            del levels[ticks]
        else:
            levels[ticks] = upd.size
        return self._finish(upd.time.event_ns)

    def _finish(self, event_ns: int) -> List[BookIssue]:
        bid, ask = self._best_ticks(Side.BID), self._best_ticks(Side.ASK)
        if bid is not None and ask is not None and bid >= ask:
            return [BookIssue.CROSSED if bid > ask else BookIssue.LOCKED]
        self.last_valid_book_ns = event_ns
        return []

    def _best_ticks(self, side: Side) -> Optional[int]:
        levels = self._sides[side]
        if not levels:
            return None
        return max(levels) if side is Side.BID else min(levels)

    def levels(self, side: Side, n: Optional[int] = None) -> Tuple[PriceLevel, ...]:
        ordered = sorted(self._sides[side].items(), reverse=side is Side.BID)
        if n is not None:
            ordered = ordered[:n]
        return tuple(PriceLevel(self.scale.to_price(t), s) for t, s in ordered)

    def best_bid(self) -> Optional[PriceLevel]:
        top = self.levels(Side.BID, 1)
        return top[0] if top else None

    def best_ask(self) -> Optional[PriceLevel]:
        top = self.levels(Side.ASK, 1)
        return top[0] if top else None

    def state_key(self) -> Tuple:
        return (tuple(sorted(self._sides[Side.BID].items())), tuple(sorted(self._sides[Side.ASK].items())))
