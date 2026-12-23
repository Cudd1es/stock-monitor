"""Per-symbol order books behind the sequencer, plus data quality.

quality() is the consumer-side freshness check: it decides from the time of
the last clean book change and the caller's clock, never from a status some
writer stored earlier.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, FrozenSet, Optional, Tuple

from level2.book import BookIssue, OrderBook
from level2.config import Level2Config
from level2.models import (
    BookSnapshot,
    BookUpdate,
    DataQuality,
    MarketEvent,
    PriceScale,
    QualityStatus,
    SequenceScope,
    Trade,
)
from level2.sequencer import Sequencer


@dataclass(frozen=True)
class TrackerOutcome:
    resync_symbols: FrozenSet[str] = frozenset()
    resubscribe_symbols: FrozenSet[str] = frozenset()
    trades: Tuple[Trade, ...] = ()


@dataclass
class _Counters:
    gaps: int = 0
    duplicates: int = 0
    stale_epoch: int = 0
    book_issues: int = 0
    crossed_or_locked: int = 0
    has_snapshot: bool = False
    last_event_ns: Optional[int] = None
    scope: SequenceScope = SequenceScope.PER_SYMBOL


class BookTracker:
    def __init__(self, config: Level2Config):
        self.config = config
        self.scale = PriceScale(config.price_tick)
        self.sequencer = Sequencer(config.resync_buffer_max_events, config.resync_buffer_max_ms)
        self._books: Dict[str, OrderBook] = {}
        self._scales: Dict[str, PriceScale] = {}
        self._counters: Dict[str, _Counters] = {}

    def book(self, symbol: str) -> OrderBook:
        if symbol not in self._books:
            scale = self._scales.get(symbol, self.scale)
            self._books[symbol] = OrderBook(symbol, scale, self.config.depth)
        return self._books[symbol]

    def set_scale(self, symbol: str, scale: PriceScale) -> None:
        """Use a symbol-specific price scale (e.g. from a recording header)."""
        self._scales[symbol] = scale
        if symbol in self._books and self._books[symbol].scale != scale:
            self._books[symbol] = OrderBook(symbol, scale, self.config.depth)  # needs a new snapshot

    def begin_epoch(self, epoch: int) -> None:
        self.sequencer.begin_epoch(epoch)

    def _c(self, symbol: str) -> _Counters:
        return self._counters.setdefault(symbol, _Counters())

    def symbols(self) -> Tuple[str, ...]:
        return tuple(self._counters)

    def on_event(self, event: MarketEvent) -> TrackerOutcome:
        c = self._c(event.symbol)
        c.scope = event.source.sequence_scope
        c.last_event_ns = event.time.event_ns
        if isinstance(event, BookSnapshot) and event.time.connection_epoch >= self.sequencer.min_epoch:
            rejected = self.book(event.symbol).check_snapshot(event)
            if rejected:
                # an unusable snapshot never counts as synchronization; ask for another
                c.book_issues += len(rejected)
                self.sequencer.register(event.symbol, event.source)
                again = frozenset({event.symbol}) if self.sequencer.is_resyncing(event.symbol) else frozenset()
                return TrackerOutcome(resync_symbols=again)
        out = self.sequencer.process(event)
        if out.dropped == "duplicate":
            c.duplicates += 1
        elif out.dropped == "stale_epoch":
            c.stale_epoch += 1
        for sym in out.resync_symbols:
            if self._c(sym).has_snapshot:
                self._c(sym).gaps += 1

        trades = []
        for ev in out.apply:
            if isinstance(ev, Trade):
                trades.append(ev)
                continue
            book = self.book(ev.symbol)
            if isinstance(ev, BookSnapshot):
                issues = book.apply_snapshot(ev)
                self._c(ev.symbol).has_snapshot = True
            elif isinstance(ev, BookUpdate):
                issues = book.apply_update(ev)
            else:  # pragma: no cover - MarketEvent is a closed union
                raise TypeError(f"unexpected event {ev!r}")
            ec = self._c(ev.symbol)
            ec.book_issues += len(issues)
            ec.crossed_or_locked += sum(i in (BookIssue.CROSSED, BookIssue.LOCKED) for i in issues)
        return TrackerOutcome(out.resync_symbols, out.resubscribe_symbols, tuple(trades))

    def quality(self, symbol: str, now_ns: int) -> DataQuality:
        c = self._counters.get(symbol, _Counters())
        last_valid = self._books[symbol].last_valid_book_ns if symbol in self._books else None
        if not c.has_snapshot:
            status = QualityStatus.UNAVAILABLE
        elif self.sequencer.is_resyncing(symbol):
            status = QualityStatus.RESYNCING
        elif last_valid is None or now_ns - last_valid > self.config.stale_after_ms * 1_000_000:
            status = QualityStatus.STALE
        elif c.scope is SequenceScope.NONE:
            status = QualityStatus.DEGRADED
        else:
            status = QualityStatus.OK
        notes = ("no sequence numbers: gaps and duplicates cannot be detected",) if c.scope is SequenceScope.NONE else ()
        age = (now_ns - c.last_event_ns) / 1_000_000 if c.last_event_ns is not None else None
        return DataQuality(
            status=status,
            last_valid_book_ns=last_valid,
            last_event_age_ms=age,
            gaps=c.gaps,
            duplicates_dropped=c.duplicates,
            stale_epoch_dropped=c.stale_epoch,
            book_issues=c.book_issues,
            crossed_or_locked=c.crossed_or_locked,
            sequence_mode=c.scope,
            notes=notes,
        )
