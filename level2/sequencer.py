"""Sequence checking: duplicates, gaps, connection epochs and resync buffering.

A sequence domain is the set of symbols that share one sequence counter:
one symbol for PER_SYMBOL providers, one channel for PER_CHANNEL providers.

Normal flow: an event with sequence last+1 is applied; <= last is a duplicate;
> last+1 is a gap. On a gap every symbol in the domain is paused (for
PER_CHANNEL the missing event's symbol is unknown) and later events are
buffered. Each paused symbol needs a snapshot. When the last one arrives, the
buffered events after the oldest snapshot must be contiguous; then each
symbol's buffered events newer than its own snapshot are applied. Any break
means the domain must be resubscribed.

Trades are delivered as soon as they arrive (they are facts, not book state)
but still take part in duplicate and contiguity checks.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, FrozenSet, List, Optional, Set, Tuple

from level2.models import BookSnapshot, MarketEvent, SequenceScope, SourceMeta, Trade


@dataclass(frozen=True)
class SeqOutcome:
    apply: Tuple[MarketEvent, ...] = ()
    resync_symbols: FrozenSet[str] = frozenset()
    resubscribe_symbols: FrozenSet[str] = frozenset()
    dropped: Optional[str] = None  # None | "duplicate" | "stale_epoch" | "buffered"


@dataclass
class _Domain:
    scope: SequenceScope
    epoch: int = 0
    last_seq: Optional[int] = None
    symbols: Set[str] = field(default_factory=set)
    resyncing: Set[str] = field(default_factory=set)
    snap_seq: Dict[str, int] = field(default_factory=dict)
    buffer: List[MarketEvent] = field(default_factory=list)

    def tail(self) -> Optional[int]:
        if self.buffer:
            return self.buffer[-1].time.sequence
        return self.last_seq


class Sequencer:
    def __init__(self, buffer_max_events: int, buffer_max_ms: int):
        self.buffer_max_events = buffer_max_events
        self.buffer_max_ns = buffer_max_ms * 1_000_000
        self._domains: Dict[Tuple, _Domain] = {}
        self._domain_of: Dict[str, Tuple] = {}

    @staticmethod
    def _key(symbol: str, source: SourceMeta) -> Tuple:
        if source.sequence_scope is SequenceScope.PER_CHANNEL:
            return ("channel", source.provider, source.venue, source.channel)
        return ("symbol", source.provider, source.venue, symbol)

    def register(self, symbol: str, source: SourceMeta) -> None:
        key = self._key(symbol, source)
        dom = self._domains.setdefault(key, _Domain(scope=source.sequence_scope))
        if symbol not in dom.symbols:
            dom.symbols.add(symbol)
            if dom.scope is not SequenceScope.NONE:
                dom.resyncing.add(symbol)  # nothing is known until a snapshot arrives
        self._domain_of[symbol] = key

    def is_resyncing(self, symbol: str) -> bool:
        key = self._domain_of.get(symbol)
        return key is not None and symbol in self._domains[key].resyncing

    def process(self, event: MarketEvent) -> SeqOutcome:
        self.register(event.symbol, event.source)
        dom = self._domains[self._domain_of[event.symbol]]
        if dom.scope is SequenceScope.NONE or event.time.sequence is None:
            if isinstance(event, BookSnapshot):
                dom.resyncing.discard(event.symbol)
            return SeqOutcome(apply=(event,))

        before = set(dom.resyncing)
        epoch = event.time.connection_epoch
        if epoch < dom.epoch:
            return SeqOutcome(dropped="stale_epoch")
        if epoch > dom.epoch:
            dom.epoch = epoch
            dom.last_seq = None
            dom.buffer.clear()
            dom.snap_seq.clear()
            dom.resyncing = set(dom.symbols)

        if isinstance(event, BookSnapshot):
            out = self._on_snapshot(dom, event)
        elif dom.resyncing:
            out = self._on_buffered(dom, event)
        else:
            out = self._on_live(dom, event)

        newly = frozenset((dom.resyncing - before) | (out.resync_symbols & dom.resyncing))
        return SeqOutcome(out.apply, newly, out.resubscribe_symbols, out.dropped)

    # --- states -------------------------------------------------------------

    def _on_live(self, dom: _Domain, event: MarketEvent) -> SeqOutcome:
        seq = event.time.sequence
        if dom.last_seq is not None and seq <= dom.last_seq:
            return SeqOutcome(dropped="duplicate")
        if dom.last_seq is None or seq == dom.last_seq + 1:
            dom.last_seq = seq
            return SeqOutcome(apply=(event,))
        # gap
        dom.resyncing = set(dom.symbols)
        dom.snap_seq.clear()
        dom.buffer = [event]
        if isinstance(event, Trade):
            return SeqOutcome(apply=(event,), resync_symbols=frozenset(dom.resyncing))
        return SeqOutcome(resync_symbols=frozenset(dom.resyncing), dropped="buffered")

    def _on_buffered(self, dom: _Domain, event: MarketEvent) -> SeqOutcome:
        seq = event.time.sequence
        tail = dom.tail()
        if tail is not None and seq <= tail:
            return SeqOutcome(dropped="duplicate")
        dom.buffer.append(event)
        first = dom.buffer[0].time.received_ns
        if len(dom.buffer) > self.buffer_max_events or event.time.received_ns - first > self.buffer_max_ns:
            return self._resubscribe(dom, ())
        if isinstance(event, Trade):
            return SeqOutcome(apply=(event,))
        return SeqOutcome(dropped="buffered")

    def _on_snapshot(self, dom: _Domain, snap: BookSnapshot) -> SeqOutcome:
        seq = snap.time.sequence
        if snap.symbol not in dom.resyncing:
            # a routine snapshot outside resync replaces the book
            if dom.scope is SequenceScope.PER_SYMBOL:
                dom.last_seq = seq
            elif dom.last_seq is None or seq > dom.last_seq:
                dom.last_seq = seq
            return SeqOutcome(apply=(snap,))

        dom.snap_seq[snap.symbol] = seq
        dom.resyncing.discard(snap.symbol)
        if dom.resyncing:
            return SeqOutcome(apply=(snap,))  # wait for the rest of the domain

        lowest = min(dom.snap_seq.values())
        pending = [e for e in dom.buffer if e.time.sequence > lowest]
        expected = lowest + 1
        for e in pending:
            if e.time.sequence != expected:
                return self._resubscribe(dom, (snap,))
            expected += 1

        replay = tuple(
            e for e in pending
            if not isinstance(e, Trade) and e.time.sequence > dom.snap_seq.get(e.symbol, lowest)
        )
        dom.last_seq = max([*dom.snap_seq.values()] + [e.time.sequence for e in dom.buffer])
        dom.buffer = []
        dom.snap_seq.clear()
        return SeqOutcome(apply=(snap,) + replay)

    def _resubscribe(self, dom: _Domain, apply: Tuple[MarketEvent, ...]) -> SeqOutcome:
        dom.buffer = []
        dom.snap_seq.clear()
        dom.last_seq = None
        dom.resyncing = set(dom.symbols)
        return SeqOutcome(apply=apply, resubscribe_symbols=frozenset(dom.symbols))
