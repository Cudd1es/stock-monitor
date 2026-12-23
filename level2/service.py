"""Level 2 collector: provider -> tracker -> recorder, with reconnects.

Run: python -m level2.service --config config.yaml [--seconds N] [--replay FILE ...]

The generic outer loop owns reconnects, exponential backoff and heartbeat
timeouts so that each provider only has to connect, subscribe and yield
normalized events. Every reconnect raises the connection epoch so late
packets from an older connection are dropped by the sequencer.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Dict, Iterator, Optional, Sequence, Set, Tuple

from level2.config import Level2Config, load_level2_config
from level2.models import BookSnapshot, MarketEvent, PriceScale, RunMode
from level2.providers.base import MarketDataProvider, ProviderDisconnected
from level2.recorder import Recorder
from level2.tracker import BookTracker

log = logging.getLogger("level2.service")
_RECORD_FIELDS = set(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {"message", "asctime"}


class KeyValueFormatter(logging.Formatter):
    """Appends the `extra` fields of a record as key=value pairs."""

    def format(self, record: logging.LogRecord) -> str:
        base = super().format(record)
        extras = {k: v for k, v in vars(record).items() if k not in _RECORD_FIELDS}
        return base + "".join(f" {k}={v}" for k, v in sorted(extras.items()))


@dataclass(frozen=True)
class ReconnectPolicy:
    initial_ms: int
    max_ms: int
    heartbeat_timeout_ms: int

    def delays(self) -> Iterator[float]:
        delay = self.initial_ms
        while True:
            yield min(delay, self.max_ms) / 1000
            delay = min(delay * 2, self.max_ms)

    @staticmethod
    def from_config(config: Level2Config) -> "ReconnectPolicy":
        return ReconnectPolicy(config.reconnect_initial_ms, config.reconnect_max_ms, config.heartbeat_timeout_ms)


@dataclass
class ServiceStats:
    events: int = 0
    reconnects: int = 0
    heartbeat_timeouts: int = 0
    resyncs: int = 0
    resubscribes: int = 0
    rejected_symbols: Tuple[str, ...] = ()
    granted_depth: Dict[str, int] = field(default_factory=dict)


class _Reconnect(Exception):
    pass


class _Stopped(Exception):
    pass


class _Session:
    """One connection's worth of event handling."""

    def __init__(self, provider: MarketDataProvider, tracker: BookTracker, recorder: Optional[Recorder],
                 stats: ServiceStats):
        self.provider = provider
        self.tracker = tracker
        self.recorder = recorder
        self.stats = stats
        self.live = provider.capabilities().live
        self.awaiting_record_snapshot: Set[str] = set()

    async def handle(self, event: MarketEvent) -> None:
        out = self.tracker.on_event(event)
        if self.recorder is not None:
            if self.recorder.write(event):
                if isinstance(event, BookSnapshot):
                    self.awaiting_record_snapshot.discard(event.symbol)
            elif self.live and event.symbol not in self.awaiting_record_snapshot:
                # a new recording file (e.g. a new day) must start with a snapshot
                self.awaiting_record_snapshot.add(event.symbol)
                await self.handle(await self.provider.request_snapshot(event.symbol))
        if out.resubscribe_symbols:
            self.stats.resubscribes += 1
            log.warning("resubscribing after unrecoverable gap",
                        extra={"symbols": sorted(out.resubscribe_symbols), "provider": self.provider.name})
            raise _Reconnect("resubscribe")
        for symbol in sorted(out.resync_symbols):
            self.stats.resyncs += 1
            log.info("sequence gap, resyncing", extra={"symbol": symbol, "provider": self.provider.name,
                                                       "sequence": event.time.sequence})
            if self.live:
                await self.handle(await self.provider.request_snapshot(symbol))
            # recorded sources replay their recorded resync snapshot instead


async def _next_event(iterator, stop: asyncio.Event, timeout_s: float) -> MarketEvent:
    next_task = asyncio.ensure_future(iterator.__anext__())
    stop_task = asyncio.ensure_future(stop.wait())
    try:
        done, _ = await asyncio.wait({next_task, stop_task}, timeout=timeout_s,
                                     return_when=asyncio.FIRST_COMPLETED)
    finally:
        stop_task.cancel()
    if next_task in done:
        return next_task.result()  # may raise StopAsyncIteration or ProviderDisconnected
    next_task.cancel()
    if stop.is_set():
        raise _Stopped()
    raise asyncio.TimeoutError()


async def run_service(provider_factory: Callable[[], MarketDataProvider], config: Level2Config,
                      tracker: BookTracker, recorder: Optional[Recorder], policy: ReconnectPolicy,
                      stop: asyncio.Event, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                      now_ns: Callable[[], int] = time.time_ns) -> ServiceStats:
    stats = ServiceStats()
    epoch = 0
    delays = policy.delays()
    timeout_s = policy.heartbeat_timeout_ms / 1000
    while not stop.is_set():
        provider = provider_factory()
        provider.connection_epoch = epoch
        try:
            await provider.connect()
            results = await provider.subscribe(list(config.symbols), config.depth)
            stats.rejected_symbols = tuple(r.symbol for r in results if not r.accepted)
            for r in results:
                if not r.accepted:
                    log.warning("subscription rejected", extra={"symbol": r.symbol, "reason": r.reason})
                    continue
                stats.granted_depth[r.symbol] = r.depth_granted
                if r.depth_granted < config.depth:
                    log.warning("fewer levels granted than configured",
                                extra={"symbol": r.symbol, "granted": r.depth_granted, "wanted": config.depth})
            if not stats.granted_depth:
                log.error("no symbol accepted; stopping", extra={"provider": provider.name})
                await provider.close()
                return stats
            session = _Session(provider, tracker, recorder, stats)
            iterator = provider.events().__aiter__()
            while True:
                try:
                    event = await _next_event(iterator, stop, timeout_s)
                except StopAsyncIteration:
                    await provider.close()
                    return stats
                except _Stopped:
                    await provider.close()
                    return stats
                except asyncio.TimeoutError:
                    stats.heartbeat_timeouts += 1
                    raise _Reconnect(f"no event for {policy.heartbeat_timeout_ms} ms")
                stats.events += 1
                delays = policy.delays()  # a working connection resets the backoff
                await session.handle(event)
        except (ProviderDisconnected, OSError, _Reconnect) as e:
            try:
                await provider.close()
            except Exception:  # closing a broken connection may fail; nothing to do about it
                pass
            if not provider.capabilities().live:
                log.error("recorded source failed; not reconnecting", extra={"reason": str(e)})
                return stats
            stats.reconnects += 1
            epoch += 1
            delay = next(delays)
            log.warning("reconnecting", extra={"provider": provider.name, "reason": str(e),
                                               "delay_s": delay, "epoch": epoch})
            await sleep(delay)
    return stats


# --- CLI ----------------------------------------------------------------------

def _build(config: Level2Config, args) -> Tuple[Callable[[], MarketDataProvider], RunMode]:
    if config.provider == "mock":
        from level2.providers.mock import MockMarketDataProvider

        def factory() -> MarketDataProvider:
            return MockMarketDataProvider(seed=config.seed, n_events=10**12, start_ns=time.time_ns(),
                                          clock=time.time_ns, interval_s=0.001)
        return factory, RunMode.MOCK
    if config.provider == "replay":
        from level2.providers.replay import ReplayProvider, VirtualClock
        if not args.replay:
            raise SystemExit("provider replay needs --replay FILE ...")
        clock = VirtualClock()
        return (lambda: ReplayProvider(args.replay, speed=args.speed, clock=clock)), RunMode.REPLAY
    raise SystemExit(f"unsupported provider {config.provider!r}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m level2.service", description=__doc__.splitlines()[0])
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--seconds", type=float, default=None, help="stop after this many seconds")
    parser.add_argument("--replay", nargs="*", default=[], help="recording files for provider: replay")
    parser.add_argument("--speed", type=float, default=None, help="replay speed; omit for as fast as possible")
    args = parser.parse_args(argv)

    try:
        config = load_level2_config(args.config)
    except ValueError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    if not config.enabled:
        print(f"{args.config}: level2.enabled is false; nothing to do", file=sys.stderr)
        return 2
    if not config.symbols:
        print(f"{args.config}: level2.symbols is empty", file=sys.stderr)
        return 2
    handler = logging.StreamHandler()
    handler.setFormatter(KeyValueFormatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    factory, run_mode = _build(config, args)
    tracker = BookTracker(config)
    recorder = None
    if config.record.enabled:
        if run_mode is RunMode.REPLAY:
            log.warning("recording is disabled while replaying")
        else:
            recorder = Recorder(config.record.path, config.provider, run_mode, simulated=run_mode is RunMode.MOCK,
                                scale=PriceScale(config.price_tick))

    async def go() -> ServiceStats:
        stop = asyncio.Event()
        if args.seconds is not None:
            asyncio.get_running_loop().call_later(args.seconds, stop.set)
        return await run_service(factory, config, tracker, recorder, ReconnectPolicy.from_config(config), stop)

    try:
        stats = asyncio.run(go())
    finally:
        if recorder is not None:
            recorder.close()
    now = time.time_ns()
    for symbol in tracker.symbols():
        q = tracker.quality(symbol, now)
        log.info("final quality", extra={"symbol": symbol, "status": q.status.value, "gaps": q.gaps,
                                         "duplicates": q.duplicates_dropped})
    log.info("stopped", extra={"events": stats.events, "reconnects": stats.reconnects, "resyncs": stats.resyncs})
    return 0


if __name__ == "__main__":
    sys.exit(main())
