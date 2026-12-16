"""REST API tests (httpx against the ASGI app, lifespan running)."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import normalize_database_url
from app.main import create_app
from tests.conftest import make_settings



async def order(c: httpx.AsyncClient, **kw: object) -> httpx.Response:
    body = {"client_id": "alice", "type": "limit", **kw}
    return await c.post("/api/orders", json=body)


async def test_health(client: httpx.AsyncClient) -> None:
    r = await client.get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


async def test_crossing_limit_orders_trade_at_resting_price(client: httpx.AsyncClient) -> None:
    r1 = await order(client, side="sell", qty=10, price_cents=10_050)
    assert r1.status_code == 201 and r1.json()["status"] == "new"
    r2 = await order(client, side="buy", qty=4, price_cents=10_100, client_id="bob")
    body = r2.json()
    assert body["status"] == "filled"
    assert body["trades"][0]["price_cents"] == 10_050
    assert body["trades"][0]["qty"] == 4
    assert body["trades"][0]["sell_order_id"] == r1.json()["order_id"]

    book = (await client.get("/api/book?depth=5")).json()
    assert book["asks"] == [{"price_cents": 10_050, "qty": 6, "orders": 1}]
    assert book["bids"] == []

    trades = (await client.get("/api/trades?limit=10")).json()
    assert [t["qty"] for t in trades] == [4]

    stats = (await client.get("/api/stats")).json()
    assert stats["last_price_cents"] == 10_050
    assert stats["trades_total"] == 1 and stats["orders_total"] == 2
    assert stats["db"]["mode"] == "memory"


async def test_market_order_leftover_dropped(client: httpx.AsyncClient) -> None:
    await order(client, side="sell", qty=3, price_cents=10_000)
    r = await client.post("/api/orders", json={"side": "buy", "type": "market", "qty": 10, "client_id": "bob"})
    body = r.json()
    assert r.status_code == 201
    assert body["status"] == "expired" and body["filled_qty"] == 3 and body["remaining_qty"] == 0
    book = (await client.get("/api/book")).json()
    assert book["bids"] == [] and book["asks"] == []


async def test_book_aggregation_spread_mid(client: httpx.AsyncClient) -> None:
    await order(client, side="buy", qty=5, price_cents=9_990)
    await order(client, side="buy", qty=7, price_cents=9_990)
    await order(client, side="sell", qty=2, price_cents=10_011)
    book = (await client.get("/api/book")).json()
    assert book["bids"] == [{"price_cents": 9_990, "qty": 12, "orders": 2}]
    assert book["spread_cents"] == 21 and book["mid_cents"] == 10_000


@pytest.mark.parametrize("payload, fragment", [
    ({"side": "buy", "type": "limit", "qty": 1.5, "price_cents": 100, "client_id": "a"}, "qty"),
    ({"side": "buy", "type": "limit", "qty": 1, "price_cents": 100.25, "client_id": "a"}, "price_cents"),
    ({"side": "buy", "type": "limit", "qty": 1, "price_cents": 100.0, "client_id": "a"}, "price_cents"),
    ({"side": "buy", "type": "limit", "qty": "5", "price_cents": 100, "client_id": "a"}, "qty"),
    ({"side": "buy", "type": "limit", "qty": 0, "price_cents": 100, "client_id": "a"}, "qty"),
    ({"side": "buy", "type": "limit", "qty": 10_001, "price_cents": 100, "client_id": "a"}, "qty"),
    ({"side": "buy", "type": "limit", "qty": 1, "price_cents": 0, "client_id": "a"}, "price_cents"),
    ({"side": "buy", "type": "limit", "qty": 1, "price_cents": 10_000_001, "client_id": "a"}, "price_cents"),
    ({"side": "buy", "type": "limit", "qty": 1, "client_id": "a"}, "required for limit"),
    ({"side": "buy", "type": "market", "qty": 1, "price_cents": 5, "client_id": "a"}, "must not be sent"),
    ({"side": "hold", "type": "limit", "qty": 1, "price_cents": 5, "client_id": "a"}, "side"),
    ({"side": "buy", "type": "stop", "qty": 1, "price_cents": 5, "client_id": "a"}, "type"),
    ({"side": "buy", "type": "limit", "qty": 1, "price_cents": 5, "client_id": "a", "extra": 1}, "extra"),
    ({"side": "buy", "type": "limit", "qty": 1, "price_cents": 5, "client_id": "bad id!"}, "client_id"),
    ({"side": "buy", "type": "limit", "qty": 1, "price_cents": 5, "client_id": "sim-bot"}, "reserved"),
    ({"side": "buy", "type": "limit", "qty": 1, "price_cents": 5}, "client_id"),
])
async def test_validation_errors_are_clear(client: httpx.AsyncClient, payload: dict, fragment: str) -> None:
    r = await client.post("/api/orders", json=payload)
    assert r.status_code == 422, r.text
    body = r.json()
    assert body["error"] == "validation_error"
    assert fragment in body["message"], body["message"]


async def test_cancel_flow(client: httpx.AsyncClient) -> None:
    oid = (await order(client, side="buy", qty=5, price_cents=9_000)).json()["order_id"]

    r = await client.delete(f"/api/orders/{oid}?client_id=mallory")
    assert r.status_code == 403 and r.json()["error"] == "not_owner"

    r = await client.delete(f"/api/orders/{oid}?client_id=alice")
    assert r.status_code == 200
    assert r.json() == {"order_id": oid, "status": "cancelled", "filled_qty": 0, "cancelled_qty": 5}

    r = await client.delete(f"/api/orders/{oid}?client_id=alice")
    assert r.status_code == 409 and r.json()["error"] == "order_cancelled"

    r = await client.delete("/api/orders/987654?client_id=alice")
    assert r.status_code == 404 and r.json()["error"] == "order_unknown"

    r = await client.delete(f"/api/orders/{oid}")
    assert r.status_code == 422  # client_id is required


async def test_cancel_filled_order_is_conflict(client: httpx.AsyncClient) -> None:
    oid = (await order(client, side="sell", qty=1, price_cents=100)).json()["order_id"]
    await order(client, side="buy", qty=1, price_cents=100, client_id="bob")
    r = await client.delete(f"/api/orders/{oid}?client_id=alice")
    assert r.status_code == 409 and "filled" in r.json()["message"]


async def test_open_orders_per_client(client: httpx.AsyncClient) -> None:
    a = (await order(client, side="buy", qty=5, price_cents=9_000)).json()["order_id"]
    await order(client, side="buy", qty=5, price_cents=9_001, client_id="bob")
    await order(client, side="sell", qty=2, price_cents=9_000, client_id="carol")  # hits bob's 9001 first
    await order(client, side="sell", qty=1, price_cents=9_000, client_id="carol")
    mine = (await client.get("/api/orders?client_id=alice")).json()
    assert len(mine) == 1 and mine[0]["order_id"] == a and mine[0]["remaining_qty"] == 5
    bob = (await client.get("/api/orders?client_id=bob")).json()
    assert bob[0]["filled_qty"] == 3 and bob[0]["status"] == "partially_filled"


async def test_query_param_validation(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/book?depth=0")).status_code == 422
    assert (await client.get("/api/book?depth=51")).status_code == 422
    assert (await client.get("/api/trades?limit=1000")).status_code == 422


async def test_unknown_api_route_is_json_404(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/nope")
    assert r.status_code == 404 and r.json()["error"] == "not_found"


async def test_rate_limit() -> None:
    application = create_app(make_settings(rate_limit_enabled=True, rate_limit_per_sec=1, rate_limit_burst=3))
    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            codes = [(await order(c, side="buy", qty=1, price_cents=100)).status_code for _ in range(5)]
            assert codes[:3] == [201, 201, 201]
            assert 429 in codes[3:]
            # reads are not limited
            assert (await c.get("/api/book")).status_code == 200


async def test_simulator_toggle(client: httpx.AsyncClient) -> None:
    assert (await client.post("/api/simulator/start")).json() == {"running": True}
    assert (await client.get("/api/stats")).json()["simulator_running"] is True
    assert (await client.post("/api/simulator/stop")).json() == {"running": False}
    assert (await client.post("/api/simulator/jump")).status_code == 404


def test_spa_fallback_and_assets(spa_dir: Path) -> None:
    application = create_app(make_settings(static_dir=str(spa_dir)))
    with TestClient(application) as c:
        for path in ("/", "/trade/DEMO", "/some/deep/link?x=1"):
            r = c.get(path)
            assert r.status_code == 200 and "Mini Stock Exchange" in r.text, path
        assert c.get("/assets/app.js").text == "console.log('hi')"
        assert c.get("/favicon.svg").status_code == 200
        assert c.get("/assets/missing.js").status_code == 404
        assert c.get("/api/missing").status_code == 404
        assert c.get("/health").json() == {"status": "ok"}
        assert c.get("/../../etc/passwd").status_code in (200, 404)  # never escapes dist
        assert "root:" not in c.get("/..%2f..%2fetc/passwd").text


def test_app_boots_without_frontend_build() -> None:
    application = create_app(make_settings(static_dir=None))
    with TestClient(application) as c:
        assert c.get("/health").status_code == 200
        r = c.get("/")
        assert r.status_code in (200, 404)


@pytest.mark.parametrize("raw, expected", [
    ("postgres://u:p@h:5432/db", "postgresql+psycopg://u:p@h:5432/db"),
    ("postgresql://u:p@h/db", "postgresql+psycopg://u:p@h/db"),
    ("postgresql+psycopg://u@h/db", "postgresql+psycopg://u@h/db"),
    (None, None),
    ("", None),
])
def test_database_url_normalised(raw: str | None, expected: str | None) -> None:
    assert normalize_database_url(raw) == expected
    assert make_settings(database_url=raw).sqlalchemy_url == expected
