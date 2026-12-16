"""WebSocket tests: snapshot on connect, coalesced live updates, slow clients."""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services.ws_manager import WSManager
from tests.conftest import make_settings


def _recv_until(ws, kind: str, max_msgs: int = 50) -> dict:
    for _ in range(max_msgs):
        msg = ws.receive_json()
        if msg["type"] == kind:
            return msg
    raise AssertionError(f"no {kind} message")


def test_snapshot_then_live_update(sync_client: TestClient) -> None:
    sync_client.post("/api/orders", json={"side": "sell", "type": "limit", "qty": 5, "price_cents": 10_000, "client_id": "a"})
    with sync_client.websocket_connect("/ws") as ws:
        snap = ws.receive_json()
        assert snap["type"] == "snapshot"
        assert snap["book"]["asks"][0] == {"price_cents": 10_000, "qty": 5, "orders": 1}
        assert snap["trades"] == [] and "stats" in snap

        sync_client.post("/api/orders", json={"side": "buy", "type": "limit", "qty": 2, "price_cents": 10_000, "client_id": "b"})
        upd = _recv_until(ws, "update")
        while not upd["trades"]:
            upd = _recv_until(ws, "update")
        assert upd["trades"][0]["price_cents"] == 10_000 and upd["trades"][0]["qty"] == 2
        assert upd["book"]["asks"][0]["qty"] == 3
        assert upd["stats"]["trades_total"] == 1

        ws.send_text(json.dumps({"type": "ping"}))
        _recv_until(ws, "pong")


def test_snapshot_includes_last_trades(sync_client: TestClient) -> None:
    for i in range(60):
        sync_client.post("/api/orders", json={"side": "sell", "type": "limit", "qty": 1, "price_cents": 100 + i, "client_id": "a"})
        sync_client.post("/api/orders", json={"side": "buy", "type": "market", "qty": 1, "client_id": "b"})
    with sync_client.websocket_connect("/ws") as ws:
        snap = ws.receive_json()
        assert len(snap["trades"]) == 50
        assert snap["trades"][-1]["price_cents"] == 159


def test_updates_are_coalesced() -> None:
    """A burst of 300 orders must produce far fewer than 300 broadcasts."""
    app = create_app(make_settings(ws_max_broadcasts_per_sec=10))
    with TestClient(app) as c:
        with c.websocket_connect("/ws") as ws:
            ws.receive_json()
            svc = app.state.service

            async def burst() -> None:
                for i in range(150):
                    await svc.submit_order("sell", "limit", 1, 1_000 + i, "a")
                    await svc.submit_order("buy", "market", 1, None, "b")

            before = svc.broadcasts
            c.portal.call(burst)
            c.portal.call(asyncio.sleep, 0.5)
            sent = svc.broadcasts - before
            assert 1 <= sent <= 10, sent
            # every trade still reaches the client, across the coalesced messages
            got = 0
            while got < 150:
                msg = ws.receive_json()
                if msg["type"] == "update":
                    got += len(msg["trades"])
            assert got == 150


@pytest.mark.asyncio
async def test_slow_client_is_dropped_without_blocking() -> None:
    class StuckSocket:
        def __init__(self) -> None:
            self.closed_with: int | None = None

        async def send_text(self, _: str) -> None:
            await asyncio.sleep(3600)  # never completes

        async def close(self, code: int = 1000) -> None:
            self.closed_with = code

    mgr = WSManager(queue_max=4, max_clients=10, send_timeout_s=60)
    sock = StuckSocket()
    mgr.register(sock, "snapshot")  # type: ignore[arg-type]
    for i in range(10):
        mgr.publish(f"m{i}")  # must never block
    await asyncio.sleep(0.05)
    assert mgr.count == 0 and mgr.dropped_slow >= 1
    assert sock.closed_with == 1011


@pytest.mark.asyncio
async def test_dead_client_is_dropped() -> None:
    class DeadSocket:
        async def send_text(self, _: str) -> None:
            raise RuntimeError("connection reset")

        async def close(self, code: int = 1000) -> None:
            pass

    mgr = WSManager(queue_max=4, max_clients=10, send_timeout_s=1)
    mgr.register(DeadSocket(), "snapshot")  # type: ignore[arg-type]
    await asyncio.sleep(0.05)
    assert mgr.count == 0
