#!/usr/bin/env python3
"""End-to-end smoke test against a running Mini Stock Exchange.

    python scripts/smoke_test.py --base-url http://localhost:8000 \
        [--database-url postgresql://exchange:exchange@localhost:5432/exchange]

Checks: /health, crossing limit orders produce a trade at the resting price,
a market order, a cancel (and double-cancel error), WebSocket snapshot + live
update, and that the trades reach PostgreSQL. Works on a live book: the
simulator is paused during the test and restored afterwards.
Needs: httpx, websockets (+ psycopg for --database-url). Exit code 0 = pass.
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
import time

import httpx
from websockets.sync.client import connect as ws_connect

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}{' - ' + detail if detail else ''}", flush=True)
    return ok


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:8000")
    ap.add_argument("--database-url", default=None)
    ap.add_argument("--wait", type=int, default=90, help="seconds to wait for /health (cold start)")
    args = ap.parse_args()
    base = args.base_url.rstrip("/")
    ws_url = ("wss://" if base.startswith("https") else "ws://") + base.split("://", 1)[1] + "/ws"
    me = "smoke-" + secrets.token_hex(4)
    c = httpx.Client(base_url=base, timeout=15)

    # 1. health (with cold-start wait)
    deadline = time.time() + args.wait
    healthy = False
    while time.time() < deadline:
        try:
            healthy = c.get("/health").status_code == 200
            if healthy:
                break
        except httpx.TransportError:
            pass
        time.sleep(1)
    if not check("GET /health returns 200", healthy):
        return 1

    stats = c.get("/api/stats").json()
    sim_was_running = bool(stats.get("simulator_running"))
    if sim_was_running:
        r = c.post("/api/simulator/stop")
        check("pause simulator for a deterministic test", r.status_code == 200, r.text[:80])
        time.sleep(0.3)

    my_ids: list[int] = []
    try:
        def order(**kw: object) -> dict:
            r = c.post("/api/orders", json={"client_id": me, **kw})
            if r.status_code != 201:
                raise AssertionError(f"order rejected {r.status_code}: {r.text}")
            body = r.json()
            my_ids.append(body["order_id"])
            return body

        # 2. crossing limit orders
        book = c.get("/api/book").json()
        bb, ba = book["best_bid_cents"], book["best_ask_cents"]
        sell_px = (bb + 1) if bb is not None else 10_000
        if ba is not None and ba <= sell_px:
            sell_px = ba  # one-tick spread: join the best ask queue
        own_best = ba is None or sell_px < ba
        sell = order(side="sell", type="limit", qty=2, price_cents=sell_px)
        check("limit sell rests (no trade)", sell["status"] == "new" and not sell["trades"], json.dumps(sell)[:120])
        buy_limit = sell_px + 50
        buy = order(side="buy", type="limit", qty=2, price_cents=buy_limit)
        t = buy["trades"]
        ok = bool(t) and t[0]["price_cents"] == sell_px and all(x["price_cents"] <= buy_limit for x in t)
        check("crossing limit buy trades at the RESTING price", ok,
              f"trades={[(x['price_cents'], x['qty']) for x in t]}, limit={buy_limit}, resting={sell_px}")
        if own_best:
            check("trade matched our own resting sell (price-time priority)",
                  t[0]["sell_order_id"] == sell["order_id"] and buy["status"] == "filled")

        # 3. market order
        if c.get("/api/book").json()["best_ask_cents"] is None:
            order(side="sell", type="limit", qty=1, price_cents=10_000)
        ask = c.get("/api/book").json()["best_ask_cents"]
        m = order(side="buy", type="market", qty=1)
        check("market buy fills at best ask", m["status"] == "filled" and m["trades"][0]["price_cents"] == ask,
              f"status={m['status']} price={m['trades'][0]['price_cents'] if m['trades'] else None} ask={ask}")
        r = c.post("/api/orders", json={"client_id": me, "side": "buy", "type": "market", "qty": 1, "price_cents": 5})
        check("market order with a price is rejected (422)", r.status_code == 422, r.json().get("message", ""))
        r = c.post("/api/orders", json={"client_id": me, "side": "buy", "type": "limit", "qty": 1, "price_cents": 100.5})
        check("float price is rejected (422)", r.status_code == 422, r.json().get("message", ""))

        # 4. cancel
        rest = order(side="buy", type="limit", qty=3, price_cents=1)
        r = c.delete(f"/api/orders/{rest['order_id']}", params={"client_id": me})
        check("cancel resting order", r.status_code == 200 and r.json()["cancelled_qty"] == 3, r.text[:100])
        r = c.delete(f"/api/orders/{rest['order_id']}", params={"client_id": me})
        check("double cancel -> 409", r.status_code == 409, r.text[:100])
        r = c.delete("/api/orders/999999999", params={"client_id": me})
        check("unknown cancel -> 404", r.status_code == 404, r.text[:100])

        # 5. websocket snapshot + live update
        with ws_connect(ws_url, open_timeout=15) as ws:
            snap = json.loads(ws.recv(timeout=10))
            check("WebSocket snapshot on connect", snap.get("type") == "snapshot" and "book" in snap and "trades" in snap,
                  f"type={snap.get('type')} trades={len(snap.get('trades', []))}")
            last_seq = snap["trades"][-1]["seq"] if snap["trades"] else 0
            sell2 = order(side="sell", type="limit", qty=1, price_cents=sell_px)
            buy2 = order(side="buy", type="limit", qty=1, price_cents=sell_px)
            got = False
            end = time.time() + 10
            while time.time() < end and not got:
                msg = json.loads(ws.recv(timeout=10))
                if msg.get("type") == "update":
                    got = any(x["seq"] > last_seq and x["buy_order_id"] == buy2["order_id"] for x in msg["trades"])
            check("WebSocket live update carries the new trade", got)
            del sell2

        # 6. persistence
        if args.database_url:
            import psycopg
            url = args.database_url.replace("postgresql+psycopg://", "postgresql://").replace("postgres://", "postgresql://", 1)
            found = 0
            end = time.time() + 15
            while time.time() < end:
                with psycopg.connect(url, connect_timeout=5) as conn:
                    found = conn.execute(
                        "SELECT count(*) FROM trades WHERE buy_order_id = ANY(%s) OR sell_order_id = ANY(%s)",
                        (my_ids, my_ids),
                    ).fetchone()[0]
                if found >= 3:
                    break
                time.sleep(0.5)
            check("trades written to PostgreSQL", found >= 3, f"{found} rows for this run's orders")
        else:
            db = c.get("/api/stats").json()["db"]
            if db["mode"] == "postgres":
                time.sleep(2)
                db = c.get("/api/stats").json()["db"]
                check("server reports trades persisted (no --database-url given)", db["state"] == "ok" and db["written"] > 0, str(db))
            else:
                check("server is in memory-only mode (no persistence to check)", True, str(db))
    except Exception as exc:  # noqa: BLE001
        check("unexpected error", False, repr(exc))
    finally:
        if sim_was_running:
            c.post("/api/simulator/start")

    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
