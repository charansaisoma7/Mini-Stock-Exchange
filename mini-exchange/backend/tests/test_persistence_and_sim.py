"""Trade writer resilience, memory-only mode, DB-down behaviour and the simulator."""

from __future__ import annotations

import asyncio
import os
import secrets
from datetime import datetime, timezone
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from app.config import Settings
from app.db import database
from app.engine import OrderBook
from app.main import create_app
from app.services.exchange_service import ExchangeService
from app.services.simulator import SIM_CLIENT_ID, Simulator
from app.services.trade_writer import TradeWriter
from app.services.ws_manager import WSManager
from tests.conftest import make_settings


UNREACHABLE_DB = "postgresql://user:pw@127.0.0.1:1/nodb"


def _row(i: int) -> dict[str, Any]:
    from datetime import datetime, timezone
    return {"buy_order_id": i, "sell_order_id": i + 1, "price_cents": 100, "qty": 1,
            "taker_side": "buy", "executed_at": datetime.now(timezone.utc)}


async def test_memory_mode_never_queues() -> None:
    w = TradeWriter(make_settings())
    assert w.mode == "memory" and w.state == "disabled"
    w.enqueue([_row(1)])
    assert w.queued == 0
    assert await w.connect_with_retry() is False


async def test_writer_retries_and_recovers(monkeypatch: pytest.MonkeyPatch) -> None:
    """DB down -> batches go back to the queue; DB up -> everything is written exactly once."""
    s = make_settings(database_url="postgresql://x@localhost/x", db_flush_interval_ms=10, db_batch_size=3)
    w = TradeWriter(s)
    w.engine = object()  # type: ignore[assignment]
    w._schema_ready = True
    w.state = "ok"
    written: list[int] = []
    healthy = {"up": False}

    def fake_insert(_engine: object, rows: list[dict[str, Any]]) -> None:
        if not healthy["up"]:
            raise ConnectionError("db down")
        written.extend(r["buy_order_id"] for r in rows)

    monkeypatch.setattr(database, "insert_trades", fake_insert)
    monkeypatch.setattr(w, "_prepare_schema", lambda: None)
    w.enqueue([_row(i) for i in range(10)])
    w.start()
    await asyncio.sleep(0.3)
    assert written == [] and w.queued == 10 and w.state == "down" and w.failures >= 1
    healthy["up"] = True
    for _ in range(100):
        await asyncio.sleep(0.05)
        if w.queued == 0:
            break
    assert written == list(range(10)), "order preserved, nothing lost or duplicated"
    assert w.state == "ok" and w.written == 10
    w.engine = None
    await w.stop()


async def test_writer_queue_is_bounded() -> None:
    s = make_settings(database_url="postgresql://x@localhost/x", db_queue_max=100, db_batch_size=1000)
    w = TradeWriter(s)
    w.enqueue([_row(i) for i in range(250)])
    assert w.queued == 100 and w.dropped == 150


async def test_matching_continues_when_db_unreachable() -> None:
    app = create_app(make_settings(database_url=UNREACHABLE_DB, db_connect_timeout_s=1,
                                   db_flush_interval_ms=50, db_retry_max_s=1))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            assert (await c.get("/health")).status_code == 200  # immediately, DB not needed
            await c.post("/api/orders", json={"side": "sell", "type": "limit", "qty": 5, "price_cents": 100, "client_id": "a"})
            r = await c.post("/api/orders", json={"side": "buy", "type": "limit", "qty": 5, "price_cents": 100, "client_id": "b"})
            assert r.json()["status"] == "filled"
            await asyncio.sleep(2.5)
            db = (await c.get("/api/stats")).json()["db"]
            assert db["mode"] == "postgres" and db["state"] == "down"
            assert db["queued"] == 1 and db["written"] == 0


async def test_simulator_stays_bounded_and_trades() -> None:
    s = make_settings(sim_seed=7, sim_max_open_orders=50, sim_anchor_price_cents=10_000,
                      sim_min_price_cents=9_000, sim_max_price_cents=11_000)
    svc = ExchangeService(s, TradeWriter(s), WSManager(8, 10, 1))
    sim = Simulator(s, svc)
    prices = []
    for _ in range(5_000):
        await sim.step()
        prices.append(sim.mid)
        assert len(sim._open) <= s.sim_max_open_orders
    assert min(prices) >= 9_000 and max(prices) <= 11_000
    assert svc.trades_total > 100
    sim_orders = [o for o in svc.book.open_orders() if o.client_id == SIM_CLIENT_ID]
    assert len(sim_orders) <= s.sim_max_open_orders
    assert all(type(p) is int for p in prices)
    bb, ba = svc.book.best_bid(), svc.book.best_ask()
    if bb is not None and ba is not None:
        assert bb < ba


async def test_simulator_start_stop_loop() -> None:
    s = make_settings(sim_orders_per_sec=200)
    svc = ExchangeService(s, TradeWriter(s), WSManager(8, 10, 1))
    sim = Simulator(s, svc)
    assert sim.start() is True and sim.start() is False
    await asyncio.sleep(0.5)
    assert await sim.stop() is True
    n = svc.orders_total
    assert n > 20
    await asyncio.sleep(0.2)
    assert svc.orders_total == n


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="set TEST_DATABASE_URL to run Postgres tests")
async def test_trades_persist_to_postgres() -> None:
    url = os.environ["TEST_DATABASE_URL"]
    s = make_settings(database_url=url, db_flush_interval_ms=50)
    engine = database.make_engine(s.sqlalchemy_url)  # type: ignore[arg-type]
    database.create_schema(engine)
    t0 = datetime.now(timezone.utc)
    price = 7_000 + secrets.randbelow(900)  # unique-ish price so a shared DB does not confuse the check
    app = create_app(s)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            for _ in range(50):  # wait for background DB init
                if (await c.get("/api/stats")).json()["db"]["state"] == "ok":
                    break
                await asyncio.sleep(0.1)
            await c.post("/api/orders", json={"side": "sell", "type": "limit", "qty": 3, "price_cents": price, "client_id": "a"})
            r = await c.post("/api/orders", json={"side": "buy", "type": "market", "qty": 3, "client_id": "b"})
            assert r.json()["trades"][0]["price_cents"] == price
            for _ in range(50):
                if (await c.get("/api/stats")).json()["db"]["written"] >= 1:
                    break
                await asyncio.sleep(0.1)
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT price_cents, qty FROM trades WHERE price_cents = :p AND executed_at >= :t"),
            {"p": price, "t": t0},
        ).all()
    assert [(r.price_cents, r.qty) for r in rows] == [(price, 3)]
    assert type(rows[0].price_cents) is int
    engine.dispose()


def test_settings_defaults_are_ints() -> None:
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    for name in ("sim_anchor_price_cents", "db_batch_size", "db_flush_interval_ms", "rate_limit_per_sec"):
        assert type(getattr(s, name)) is int
    assert OrderBook  # engine importable without web deps (see test_engine_purity)


def test_engine_has_no_web_db_or_async_imports() -> None:
    import ast
    import pathlib
    forbidden = {"fastapi", "starlette", "sqlalchemy", "psycopg", "asyncio", "pydantic", "uvicorn", "websockets"}
    engine_dir = pathlib.Path(__file__).resolve().parent.parent / "app" / "engine"
    for path in engine_dir.glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module.split(".")[0]]
            else:
                continue
            assert not forbidden.intersection(names), f"{path.name} imports {names}"
        assert "float(" not in path.read_text(), f"{path.name} uses float()"


async def test_shutdown_flushes_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    """Graceful shutdown writes everything still queued."""
    class FakeEngine:
        disposed = False

        def dispose(self) -> None:
            self.disposed = True

    s = make_settings(database_url="postgresql://x@localhost/x", db_batch_size=4, db_flush_interval_ms=60_000)
    w = TradeWriter(s)
    eng = FakeEngine()
    w.engine = eng  # type: ignore[assignment]
    w._schema_ready = True
    w.state = "ok"
    written: list[int] = []
    monkeypatch.setattr(database, "insert_trades", lambda _e, rows: written.extend(r["buy_order_id"] for r in rows))
    w.enqueue([_row(i) for i in range(3)])  # below batch size, long interval: only shutdown flushes it
    w.start()
    await asyncio.sleep(0.05)
    assert written == []
    await w.stop(flush_timeout_s=5)
    assert written == [0, 1, 2] and w.queued == 0 and eng.disposed
