import asyncio
import dataclasses
import json

from level2.book import OrderBook
from level2.config import Level2Config
from level2.models import PriceScale, event_from_dict, event_to_dict
from level2.providers.base import (
    Capabilities,
    MarketDataProvider,
    ProviderDisconnected,
    SubscriptionResult,
)
from level2.providers.mock import MockFaults, MockMarketDataProvider
from level2.service import ReconnectPolicy, main, run_service
from level2.tracker import BookTracker

SYMBOLS = ("AAA", "BBB")
CFG = Level2Config(enabled=True, symbols=SYMBOLS)
POLICY = ReconnectPolicy(initial_ms=500, max_ms=4000, heartbeat_timeout_ms=1000)


async def no_sleep(_seconds):
    return None


def truth_key(provider, symbol):
    book = OrderBook(symbol, PriceScale())
    book.apply_snapshot(asyncio.run(provider.request_snapshot(symbol)))
    return book.state_key()


def run(factory, cfg=CFG, policy=POLICY, recorder=None):
    tracker = BookTracker(cfg)

    async def go():
        return await run_service(factory, cfg, tracker, recorder, policy, asyncio.Event(), sleep=no_sleep)

    return asyncio.run(go()), tracker


def test_backoff_delays_double_and_cap():
    delays = ReconnectPolicy(500, 4000, 1000).delays()
    assert [next(delays) for _ in range(5)] == [0.5, 1.0, 2.0, 4.0, 4.0]


def test_service_reconnects_after_disconnect():
    made = []

    def factory():
        faults = MockFaults(disconnect_after=20) if not made else MockFaults()
        p = MockMarketDataProvider(seed=1, n_events=300, faults=faults)
        made.append(p)
        return p

    stats, tracker = run(factory)
    assert stats.reconnects == 1
    assert [p.connection_epoch for p in made] == [0, 1]
    for s in SYMBOLS:
        assert tracker.book(s).state_key() == truth_key(made[-1], s)


def test_service_resyncs_on_gap():
    made = []

    def factory():
        p = MockMarketDataProvider(seed=2, n_events=300, faults=MockFaults(drop_sequences=frozenset({40})))
        made.append(p)
        return p

    stats, tracker = run(factory)
    assert stats.resyncs >= 1 and stats.reconnects == 0
    for s in SYMBOLS:
        assert tracker.book(s).state_key() == truth_key(made[-1], s)
        assert not tracker.sequencer.is_resyncing(s)


def test_service_skips_rejected_symbols():
    stats, tracker = run(lambda: MockMarketDataProvider(seed=1, n_events=50, max_symbols=1, max_depth=5))
    assert stats.rejected_symbols == ("BBB",)
    assert stats.granted_depth == {"AAA": 5}
    assert "BBB" not in tracker.symbols()


# --- reconnect over a real local socket ---------------------------------------


class SocketLineProvider(MarketDataProvider):
    """Test-only provider reading JSON lines from a TCP socket."""
    name = "socket"

    def __init__(self, port, server_state):
        self.port = port
        self.state = server_state

    def capabilities(self):
        return MockMarketDataProvider(seed=0, n_events=0).capabilities()

    async def connect(self):
        self.reader, self.writer = await asyncio.open_connection("127.0.0.1", self.port)

    async def subscribe(self, symbols, depth):
        return [SubscriptionResult(s, True, depth, ("SIM",)) for s in symbols]

    async def events(self):
        while True:
            line = await self.reader.readline()
            if not line:
                raise ProviderDisconnected("server closed the connection")
            e = event_from_dict(json.loads(line))
            yield dataclasses.replace(e, time=dataclasses.replace(e.time, connection_epoch=self.connection_epoch))

    async def request_snapshot(self, symbol):
        return await self.state["mock"].request_snapshot(symbol)

    async def close(self):
        self.writer.close()


def socket_scenario(first_connection):
    """first_connection: 'close' drops the socket after 20 lines, 'hang' stops sending."""
    async def go():
        state = {"connections": 0, "mock": None, "done": False}

        async def handle(reader, writer):
            n = state["connections"]
            state["connections"] += 1
            mock = MockMarketDataProvider(seed=9, n_events=200)
            state["mock"] = mock
            await mock.connect()
            await mock.subscribe(SYMBOLS, 10)
            sent = 0
            async for e in mock.events():
                if n == 0 and sent == 20:
                    if first_connection == "hang":
                        await asyncio.sleep(30)
                    writer.close()
                    return
                writer.write((json.dumps(event_to_dict(e)) + "\n").encode())
                await writer.drain()
                sent += 1
            state["done"] = True
            await asyncio.sleep(30)  # keep the connection open; the test stops the service

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        made = []
        stop = asyncio.Event()
        tracker = BookTracker(CFG)

        def factory():
            p = SocketLineProvider(port, state)
            made.append(p)
            return p

        async def stop_when_done():
            while not state["done"]:
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.1)  # let the client drain the socket
            stop.set()

        watcher = asyncio.create_task(stop_when_done())
        policy = ReconnectPolicy(initial_ms=10, max_ms=50, heartbeat_timeout_ms=200)
        stats = await asyncio.wait_for(
            run_service(factory, CFG, tracker, None, policy, stop, sleep=no_sleep), timeout=10)
        watcher.cancel()
        server.close()
        truth = {}
        for s in SYMBOLS:
            book = OrderBook(s, PriceScale())
            book.apply_snapshot(await state["mock"].request_snapshot(s))
            truth[s] = book.state_key()
        return stats, tracker, made, truth

    return asyncio.run(go())


def test_reconnect_over_local_socket_after_close():
    stats, tracker, made, truth = socket_scenario("close")
    assert stats.reconnects >= 1 and stats.heartbeat_timeouts == 0
    assert made[1].connection_epoch > made[0].connection_epoch
    for s in SYMBOLS:
        assert tracker.book(s).state_key() == truth[s]


def test_reconnect_over_local_socket_after_heartbeat_timeout():
    stats, tracker, made, truth = socket_scenario("hang")
    assert stats.heartbeat_timeouts == 1 and stats.reconnects >= 1
    for s in SYMBOLS:
        assert tracker.book(s).state_key() == truth[s]


# --- CLI ----------------------------------------------------------------------


def test_cli_refuses_when_disabled(tmp_path, capsys):
    p = tmp_path / "config.yaml"
    p.write_text("level2:\n  enabled: false\n")
    assert main(["--config", str(p)]) == 2
    assert "level2.enabled" in capsys.readouterr().err


def test_cli_runs_mock_briefly_and_records(tmp_path):
    p = tmp_path / "config.yaml"
    rec = tmp_path / "rec"
    p.write_text(f"level2:\n  enabled: true\n  symbols: [AAA]\n  record:\n    enabled: true\n    path: {rec}\n")
    assert main(["--config", str(p), "--seconds", "0.3"]) == 0
    assert list(rec.glob("*/AAA.jsonl.gz"))
