"""Provider-agnostic interface. Reconnects, backoff and heartbeats live in service.py."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import AsyncIterator, List, Optional, Sequence, Tuple

from level2.models import BookSnapshot, Granularity, MarketEvent, PriceScale, SequenceScope


@dataclass(frozen=True)
class Capabilities:
    granularity: Granularity
    max_depth: int
    max_symbols: Optional[int]
    sequence_scope: SequenceScope
    has_exchange_time: bool
    has_trade_aggressor: bool
    # False for recorded sources: they cannot produce a fresh snapshot or
    # reconnect, so the service waits for recorded resync snapshots instead.
    live: bool = True


@dataclass(frozen=True)
class SubscriptionResult:
    symbol: str
    accepted: bool
    depth_granted: int
    venues: Tuple[str, ...]
    reason: Optional[str] = None


class ProviderDisconnected(Exception):
    """The provider's stream dropped; the service decides whether to reconnect."""


class MarketDataProvider(ABC):
    name: str = "abstract"
    # Set by the service before connect(); stamped on every event so the
    # sequencer can drop late packets from an older connection.
    connection_epoch: int = 0

    @abstractmethod
    def capabilities(self) -> Capabilities: ...

    @abstractmethod
    async def connect(self) -> None: ...

    @abstractmethod
    async def subscribe(self, symbols: Sequence[str], depth: int) -> List[SubscriptionResult]:
        """Subscribe; the stream must then start each accepted symbol with a snapshot."""

    def price_scale(self, symbol: str) -> Optional[PriceScale]:
        """The source's own price scale for a symbol, if it has one (e.g. a recording header)."""
        return None

    @abstractmethod
    def events(self) -> AsyncIterator[MarketEvent]:
        """Yield events until the stream ends; raise ProviderDisconnected if it drops."""

    @abstractmethod
    async def request_snapshot(self, symbol: str) -> BookSnapshot:
        """Return the current book with is_resync=True."""

    @abstractmethod
    async def close(self) -> None: ...
