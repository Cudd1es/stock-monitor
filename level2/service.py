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
import signal
import sys
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Dict, Iterator, Optional, Sequence, Set, Tuple

from level2.config import Level2Config, load_level2_config
from level2.models import BookSnapshot, Granularity, MarketEvent, PriceScale, QualityStatus, RunMode
from level2.providers.base import MarketDataProvider, ProviderDisconnected
from level2.recorder import Recorder, RecordingError, read_recording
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
    snapshot_requests_abandoned: Dict[str, int] = field(default_factory=dict)


MAX_SNAPSHOT_REQUESTS = 3  # per symbol, until it is in sync again


class _Reconnect(Exception):
    pass


class _Stopped(Exception):
    pass


async def _cancel(task: "asyncio.Future") -> None:
    """Cancel a task and wait until it has really finished."""
    if not task.done():
        task.cancel()
    try:
        await task
    except BaseException:  # its outcome no longer matters, only that it is gone
        pass


async def _guard(aw: Awaitable, stop: asyncio.Event, timeout_s: Optional[float], what: str):
    """Await `aw` unless stop is set first; a timeout means the connection is unusable."""
    if stop.is_set():
        if asyncio.iscoroutine(aw):
            aw.close()
        raise _Stopped()
    work = asyncio.ensure_future(aw)
    stopper = asyncio.ensure_future(stop.wait())
    try:
        done, _ = await asyncio.wait({work, stopper}, timeout=timeout_s, return_when=asyncio.FIRST_COMPLETED)
    except BaseException:
        await _cancel(work)
        raise
    finally:
        await _cancel(stopper)
    if stop.is_set():  # stop wins even when both are ready
        await _cancel(work)
        raise _Stopped()
    if work in done:
        return work.result()
    await _cancel(work)
    raise _Reconnect(f"{what} took longer than {timeout_s} s")


async def _sleep_or_stop(sleep: Callable[[float], Awaitable[None]], delay: float, stop: asyncio.Event) -> None:
    try:
        await _guard(sleep(delay), stop, None, "backoff")
    except _Stopped:
        pass


class _Session:
    """One connection's worth of event handling."""

    def __init__(self, provider: MarketDataProvider, tracker: BookTracker, recorder: Optional[Recorder],
                 stats: ServiceStats, stop: asyncio.Event, timeout_s: Optional[float]):
        self.provider = provider
        self.tracker = tracker
        self.recorder = recorder
        self.stats = stats
        self.stop = stop
        self.timeout_s = timeout_s
        self.live = provider.capabilities().live
        self.awaiting_record_snapshot: Set[str] = set()
        self.requests: Dict[str, int] = {}
        self.abandoned: Set[str] = set()

    async def _snapshot(self, symbol: str) -> BookSnapshot:
        return await _guard(self.provider.request_snapshot(symbol), self.stop, self.timeout_s, "snapshot request")

    async def _resync(self, symbol: str) -> None:
        """Request a snapshot, at most MAX_SNAPSHOT_REQUESTS times until the symbol's domain is in sync.

        Counters are cleared in handle() once the whole domain is back in sync. A resync
        asked for after the last request has already failed is where we give up.
        """
        count = self.requests.get(symbol, 0)
        if count >= MAX_SNAPSHOT_REQUESTS:
            if symbol not in self.abandoned:  # report once per episode
                self.abandoned.add(symbol)
                self.stats.snapshot_requests_abandoned[symbol] = \
                    self.stats.snapshot_requests_abandoned.get(symbol, 0) + 1
                log.error("giving up on snapshots after repeated failures; symbol stays unavailable",
                          extra={"symbol": symbol, "provider": self.provider.name,
                                 "attempts": MAX_SNAPSHOT_REQUESTS})
            return
        self.requests[symbol] = count + 1
        await self.handle(await self._snapshot(symbol))

    async def handle(self, event: MarketEvent) -> None:
        out = self.tracker.on_event(event)
        if self.recorder is not None:
            if self.recorder.write(event):  # RecordingError propagates: never treat it as a feed problem
                if isinstance(event, BookSnapshot):
                    self.awaiting_record_snapshot.discard(event.symbol)
            elif self.live and event.symbol not in self.awaiting_record_snapshot:
                # a new recording file (e.g. a new day) must start with a snapshot
                self.awaiting_record_snapshot.add(event.symbol)
                await self.handle(await self._snapshot(event.symbol))
        if out.resubscribe_symbols:
            self.stats.resubscribes += 1
            log.warning("resubscribing after unrecoverable gap",
                        extra={"symbols": sorted(out.resubscribe_symbols), "provider": self.provider.name})
            raise _Reconnect("resubscribe")
        for symbol in sorted(out.resync_symbols):
            self.stats.resyncs += 1
            log.info("resync needed", extra={"symbol": symbol, "provider": self.provider.name,
                                             "sequence": event.time.sequence})
            if self.live:
                await self._resync(symbol)
            # recorded sources replay their recorded resync snapshot instead
        for symbol in list(self.requests):
            # a shared domain completes on its last snapshot, so clear every symbol that is in sync again
            if not self.tracker.sequencer.is_resyncing(symbol) and self.tracker.quality(symbol, 0).status \
                    is not QualityStatus.UNAVAILABLE:
                del self.requests[symbol]
                self.abandoned.discard(symbol)


async def _close(provider: MarketDataProvider) -> None:
    try:
        await provider.close()
    except Exception:  # closing a broken connection may fail; nothing more to do
        log.debug("provider close failed", exc_info=True)


async def run_service(provider_factory: Callable[[], MarketDataProvider], config: Level2Config,
                      tracker: BookTracker, recorder: Optional[Recorder], policy: ReconnectPolicy,
                      stop: asyncio.Event, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                      now_ns: Callable[[], int] = time.time_ns) -> ServiceStats:
    """Run until the stream ends, stop is set, or an unrecoverable error.

    Feed problems (disconnects, OSError from the provider, timeouts, resubscribe
    requests) reconnect with backoff. Anything else, including RecordingError,
    propagates after the provider is closed.
    """
    stats = ServiceStats()
    epoch = 0
    delays = policy.delays()
    heartbeat_s = policy.heartbeat_timeout_ms / 1000
    while not stop.is_set():
        if epoch:
            tracker.begin_epoch(epoch)
        provider = provider_factory()
        provider.connection_epoch = epoch
        closed = False
        try:
            await _guard(provider.connect(), stop, heartbeat_s, "connect")
            caps = provider.capabilities()
            if caps.granularity is not Granularity.MBP:
                log.error("provider is not market-by-price; M1 supports MBP only",
                          extra={"provider": provider.name, "granularity": caps.granularity.value})
                return stats
            if caps.max_depth < config.depth:
                log.warning("provider offers fewer levels than configured",
                            extra={"provider": provider.name, "max_depth": caps.max_depth, "wanted": config.depth})
            results = await _guard(provider.subscribe(list(config.symbols), config.depth), stop, heartbeat_s,
                                   "subscribe")
            stats.rejected_symbols = tuple(r.symbol for r in results if not r.accepted)
            stats.granted_depth = {}
            for r in results:
                if not r.accepted:
                    log.warning("subscription rejected", extra={"symbol": r.symbol, "reason": r.reason})
                    continue
                stats.granted_depth[r.symbol] = r.depth_granted
                scale = provider.price_scale(r.symbol)
                if scale is not None:
                    tracker.set_scale(r.symbol, scale)
                if r.depth_granted < config.depth:
                    log.warning("fewer levels granted than configured",
                                extra={"symbol": r.symbol, "granted": r.depth_granted, "wanted": config.depth})
            if not stats.granted_depth:
                log.error("no symbol accepted; stopping", extra={"provider": provider.name})
                return stats
            # recorded sources may pause between events for as long as the recording did
            timeout_s = heartbeat_s if caps.live else None
            session = _Session(provider, tracker, recorder, stats, stop, heartbeat_s)
            iterator = provider.events().__aiter__()
            while True:
                try:
                    event = await _guard(iterator.__anext__(), stop, timeout_s, "next event")
                except StopAsyncIteration:
                    return stats
                except _Reconnect:
                    stats.heartbeat_timeouts += 1
                    raise
                stats.events += 1
                delays = policy.delays()  # a working connection resets the backoff
                await session.handle(event)
        except _Stopped:
            return stats
        except (ProviderDisconnected, OSError, _Reconnect) as e:
            await _close(provider)  # close before the backoff wait, not after it
            closed = True
            if not provider.capabilities().live:
                log.error("recorded source failed; not reconnecting", extra={"reason": str(e)})
                return stats
            stats.reconnects += 1
            epoch += 1
            delay = next(delays)
            log.warning("reconnecting", extra={"provider": provider.name, "reason": str(e),
                                               "delay_s": delay, "epoch": epoch})
            await _sleep_or_stop(sleep, delay, stop)
        finally:
            if not closed:
                await _close(provider)
    return stats


# --- CLI ----------------------------------------------------------------------

@dataclass
class _Run:
    factory: Callable[[], MarketDataProvider]
    run_mode: RunMode
    simulated: bool
    now_ns: Callable[[], int]


def _build(config: Level2Config, args) -> _Run:
    if config.provider == "mock":
        from level2.providers.mock import MockMarketDataProvider

        def factory() -> MarketDataProvider:
            return MockMarketDataProvider(seed=config.seed, n_events=10**12, start_ns=time.time_ns(),
                                          clock=time.time_ns, interval_s=0.001)
        return _Run(factory, RunMode.MOCK, True, time.time_ns)
    if config.provider == "replay":
        from level2.providers.replay import ReplayProvider, VirtualClock
        if not args.replay:
            raise SystemExit("provider replay needs --replay FILE ...")
        simulated = any(read_recording(p)[0].simulated for p in args.replay)
        clock = VirtualClock()
        # quality of a replay is judged on the replay's own clock, not today's wall clock
        return _Run(lambda: ReplayProvider(args.replay, speed=args.speed, clock=clock), RunMode.REPLAY,
                    simulated, clock.now_ns)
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
    try:
        run = _build(config, args)
    except RecordingError as e:
        print(f"cannot read recording: {e}", file=sys.stderr)
        return 2
    tracker = BookTracker(config)
    recorder = None
    if config.record.enabled:
        if run.run_mode is RunMode.REPLAY:
            log.warning("recording is disabled while replaying")
        else:
            recorder = Recorder(config.record.path, config.provider, run.run_mode, simulated=run.simulated,
                                scale=PriceScale(config.price_tick))

    async def go() -> ServiceStats:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)  # Ctrl+C stops cleanly and publishes recordings
            except (NotImplementedError, RuntimeError):  # e.g. Windows event loops
                pass
        if args.seconds is not None:
            loop.call_later(args.seconds, stop.set)
        return await run_service(run.factory, config, tracker, recorder, ReconnectPolicy.from_config(config), stop)

    try:
        stats = asyncio.run(go())
    except KeyboardInterrupt:  # platforms without loop signal handlers
        stats = ServiceStats()
    except RecordingError as e:
        log.error("recording failed; partial files kept for recover_partial()", extra={"reason": str(e)})
        if recorder is not None:
            recorder.abort()
        return 1
    if recorder is not None:
        recorder.close()
    now = run.now_ns()
    labels = {"run_mode": run.run_mode.value, "simulated": run.simulated}
    for symbol in tracker.symbols():
        q = tracker.quality(symbol, now)
        log.info("final quality", extra={"symbol": symbol, "status": q.status.value, "gaps": q.gaps,
                                         "duplicates": q.duplicates_dropped, **labels})
    log.info("stopped", extra={"events": stats.events, "reconnects": stats.reconnects, "resyncs": stats.resyncs,
                               **labels})
    return 0


if __name__ == "__main__":
    sys.exit(main())
