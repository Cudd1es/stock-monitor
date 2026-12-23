"""Sequence checking: duplicates, gaps, connection epochs and resync buffering.

A sequence domain is the set of symbols that share one sequence counter:
one symbol for PER_SYMBOL providers, one channel for PER_CHANNEL providers.

Normal flow: an event with sequence last+1 is applied; <= last is a duplicate;
> last+1 is a gap. On a gap every symbol in the domain is paused (for
PER_CHANNEL the missing event's symbol is unknown) and later events are
buffered. Each paused symbol needs a snapshot; until all of them have one,
every symbol in the domain reports resyncing. When the last snapshot arrives,
the buffered events after the oldest snapshot must be contiguous; then each
symbol's buffered events newer than its own snapshot are applied, and live
events a symbol's snapshot already covers are skipped. Any break means the
domain must be resubscribed.

A symbol joining a live PER_CHANNEL domain starts a resync episode in which
the existing symbols count as synchronized at the domain's last sequence.

Trades are delivered as soon as they arrive (they are facts, not book state)
but still take part in duplicate and contiguity checks.

begin_epoch() is called by the service on every reconnect: from then on,
events stamped with an older connection epoch are dropped, whatever their
sequence scope.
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
    # None | "duplicate" | "stale_epoch" | "buffered" | "covered_by_snapshot"
    dropped: Optional[str] = None


@dataclass
class _Domain:
    scope: SequenceScope
    epoch: int = 0
    last_seq: Optional[int] = None
    symbols: Set[str] = field(default_factory=set)
    resyncing: Set[str] = field(default_factory=set)
    snap_seq: Dict[str, int] = field(default_factory=dict)      # sync point per symbol in this episode
    skip_through: Dict[str, int] = field(default_factory=dict)  # live events a snapshot already covers
    buffer: List[MarketEvent] = field(default_factory=list)

    def tail(self) -> Optional[int]:
        if self.buffer:
            return self.buffer[-1].time.sequence
        return self.last_seq

    def reset(self) -> None:
        self.last_seq = None
        self.buffer = []
        self.snap_seq.clear()
        self.skip_through.clear()
        self.resyncing = set(self.symbols) if self.scope is not SequenceScope.NONE else set()


class Sequencer:
    def __init__(self, buffer_max_events: int, buffer_max_ms: int):
        self.buffer_max_events = buffer_max_events
        self.buffer_max_ns = buffer_max_ms * 1_000_000
        self.min_epoch = 0
        self._domains: Dict[Tuple, _Domain] = {}
        self._domain_of: Dict[str, Tuple] = {}

    @staticmethod
    def _key(symbol: str, source: SourceMeta) -> Tuple:
        if source.sequence_scope is SequenceScope.PER_CHANNEL:
            return ("channel", source.provider, source.venue, source.channel)
        return ("symbol", source.provider, source.venue, symbol)

    def register(self, symbol: str, source: SourceMeta) -> None:
        key = self._key(symbol, source)
        dom = self._domains.setdefault(key, _Domain(scope=source.sequence_scope, epoch=self.min_epoch))
        if symbol not in dom.symbols:
            if dom.scope is not SequenceScope.NONE:
                if dom.scope is SequenceScope.PER_CHANNEL and not dom.resyncing and dom.last_seq is not None:
                    # the existing symbols are in sync up to the domain's last sequence
                    for other in dom.symbols:
                        # keep coverage from an earlier snapshot that is ahead of the domain
                        dom.snap_seq[other] = max(dom.last_seq, dom.skip_through.get(other, dom.last_seq))
                dom.resyncing.add(symbol)  # nothing is known until a snapshot arrives
            dom.symbols.add(symbol)
        self._domain_of[symbol] = key

    def begin_epoch(self, epoch: int) -> None:
        """A new connection started: drop anything older and resync every domain."""
        self.min_epoch = max(self.min_epoch, epoch)
        for dom in self._domains.values():
            dom.epoch = self.min_epoch
            dom.reset()

    def is_resyncing(self, symbol: str) -> bool:
        key = self._domain_of.get(symbol)
        return key is not None and bool(self._domains[key].resyncing)

    def process(self, event: MarketEvent) -> SeqOutcome:
        epoch = event.time.connection_epoch
        if epoch < self.min_epoch:
            return SeqOutcome(dropped="stale_epoch")
        self.register(event.symbol, event.source)
        dom = self._domains[self._domain_of[event.symbol]]
        before = set(dom.resyncing)
        # epochs apply to every domain, including ones without sequence numbers (e.g. replayed recordings)
        if epoch < dom.epoch:
            return SeqOutcome(dropped="stale_epoch")
        if epoch > dom.epoch:
            dom.epoch = epoch
            dom.reset()
        if dom.scope is SequenceScope.NONE or event.time.sequence is None:
            return SeqOutcome(apply=(event,))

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
            covered = dom.skip_through.get(event.symbol)
            if covered is not None and seq >= covered:
                del dom.skip_through[event.symbol]
            if covered is not None and seq <= covered and not isinstance(event, Trade):
                return SeqOutcome(dropped="covered_by_snapshot")
            return SeqOutcome(apply=(event,))
        # gap
        dom.resyncing = set(dom.symbols)
        dom.snap_seq.clear()
        dom.skip_through.clear()
        dom.buffer = [event]
        if isinstance(event, Trade):
            return SeqOutcome(apply=(event,), resync_symbols=frozenset(dom.resyncing))
        return SeqOutcome(resync_symbols=frozenset(dom.resyncing), dropped="buffered")

    def _expired(self, dom: _Domain, now_received_ns: int) -> bool:
        return bool(dom.buffer) and (
            len(dom.buffer) > self.buffer_max_events
            or now_received_ns - dom.buffer[0].time.received_ns > self.buffer_max_ns)

    def _on_buffered(self, dom: _Domain, event: MarketEvent) -> SeqOutcome:
        seq = event.time.sequence
        tail = dom.tail()
        if tail is not None and seq <= tail:
            return SeqOutcome(dropped="duplicate")
        dom.buffer.append(event)
        if self._expired(dom, event.time.received_ns):
            return self._resubscribe(dom, ())
        if isinstance(event, Trade):
            return SeqOutcome(apply=(event,))
        return SeqOutcome(dropped="buffered")

    def _on_snapshot(self, dom: _Domain, snap: BookSnapshot) -> SeqOutcome:
        seq = snap.time.sequence
        if snap.symbol not in dom.resyncing:
            # a routine snapshot outside resync replaces that symbol's book
            if dom.scope is SequenceScope.PER_SYMBOL:
                dom.last_seq = seq
            elif dom.last_seq is not None and seq > dom.last_seq:
                dom.skip_through[snap.symbol] = max(seq, dom.skip_through.get(snap.symbol, seq))
            return SeqOutcome(apply=(snap,))

        if self._expired(dom, snap.time.received_ns):
            return self._resubscribe(dom, ())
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
        dom.last_seq = pending[-1].time.sequence if pending else lowest
        dom.skip_through = {s: q for s, q in dom.snap_seq.items() if q > dom.last_seq}
        dom.buffer = []
        dom.snap_seq.clear()
        return SeqOutcome(apply=(snap,) + replay)

    def _resubscribe(self, dom: _Domain, apply: Tuple[MarketEvent, ...]) -> SeqOutcome:
        dom.reset()
        return SeqOutcome(apply=apply, resubscribe_symbols=frozenset(dom.symbols))
