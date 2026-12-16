"""End-to-end benchmark: HTTP API + WebSocket fan-out + batched PostgreSQL writes.

    python -m benchmarks.bench_e2e --database-url postgresql://... [--orders 5000] [--concurrency 32] [--ws-clients 5]

Starts its own uvicorn server (1 worker, simulator and rate limiter off) on a
free port, connects WebSocket clients, fires orders over HTTP with a fixed
concurrency, then waits until every trade is persisted. Without
--database-url it runs in memory-only mode.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import random
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import websockets

BACKEND = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def ws_listener(url: str, counters: dict[str, int], stop: asyncio.Event) -> None:
    async with websockets.connect(url, max_size=None) as ws:
        while not stop.is_set():
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            msg = json.loads(raw)
            counters["messages"] += 1
            if msg["type"] == "update":
                counters["trades"] += len(msg["trades"])


async def run(args: argparse.Namespace) -> None:
    port = free_port()
    env = dict(os.environ)
    env.update({
        "PORT": str(port),
        "SIM_AUTOSTART": "false",
        "RATE_LIMIT_ENABLED": "false",
        "LOG_LEVEL": "WARNING",
        "STATIC_DIR": os.devnull,
        "DATABASE_URL": args.database_url or "",
    })
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--workers", "1"],
        cwd=BACKEND, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        async with httpx.AsyncClient(base_url=base, timeout=30) as c:
            for _ in range(200):
                try:
                    if (await c.get("/health")).status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                await asyncio.sleep(0.1)
            if args.database_url:
                for _ in range(200):
                    if (await c.get("/api/stats")).json()["db"]["state"] == "ok":
                        break
                    await asyncio.sleep(0.1)
            written_before = (await c.get("/api/stats")).json()["db"]["written"]

            counters = [{"messages": 0, "trades": 0} for _ in range(args.ws_clients)]
            stop = asyncio.Event()
            listeners = [asyncio.create_task(ws_listener(f"ws://127.0.0.1:{port}/ws", k, stop)) for k in counters]
            await asyncio.sleep(0.5)

            rng = random.Random(1)
            orders = []
            for i in range(args.orders):
                side = "buy" if rng.random() < 0.5 else "sell"
                if rng.random() < 0.2:
                    orders.append({"side": side, "type": "market", "qty": rng.randint(1, 50), "client_id": f"bench{i % 50}"})
                else:
                    off = rng.randint(-5, 30)
                    price = 10_000 - off if side == "buy" else 10_000 + off
                    orders.append({"side": side, "type": "limit", "qty": rng.randint(1, 50), "price_cents": price,
                                   "client_id": f"bench{i % 50}"})

            # Load generator: plain threads with one sync httpx.Client each. (httpx's async
            # client was measured at ~150 req/s on Windows, which would benchmark the client.)
            latencies: list[float] = []
            trade_counts: list[int] = []
            chunks = [orders[i::args.concurrency] for i in range(args.concurrency)]

            def worker(chunk: list[dict]) -> tuple[list[float], int]:
                lat, n = [], 0
                with httpx.Client(base_url=base, timeout=30) as sc:
                    for o in chunk:
                        t = time.perf_counter()
                        r = sc.post("/api/orders", json=o)
                        lat.append(time.perf_counter() - t)
                        r.raise_for_status()
                        n += len(r.json()["trades"])
                return lat, n

            t0 = time.perf_counter()
            results = await asyncio.gather(*(asyncio.to_thread(worker, ch) for ch in chunks))
            http_elapsed = time.perf_counter() - t0
            for lat, n in results:
                latencies.extend(lat)
                trade_counts.append(n)
            trades = sum(trade_counts)

            # Wait for the WebSocket fan-out and the DB writer to catch up.
            drain_start = time.perf_counter()
            db_written = 0
            for _ in range(600):
                stats = (await c.get("/api/stats")).json()
                db_written = stats["db"]["written"] - written_before
                ws_done = all(k["trades"] >= trades for k in counters)
                db_done = not args.database_url or db_written >= trades
                if ws_done and db_done:
                    break
                await asyncio.sleep(0.05)
            drain = time.perf_counter() - drain_start
            stop.set()
            await asyncio.gather(*listeners, return_exceptions=True)
    finally:
        proc.terminate()
        proc.wait(timeout=20)

    latencies.sort()
    p = lambda q: latencies[min(len(latencies) - 1, int(len(latencies) * q))] * 1000  # noqa: E731
    mode = "PostgreSQL (batched writes)" if args.database_url else "memory-only"
    print(f"## End-to-end benchmark ({args.orders:,} orders over HTTP, concurrency {args.concurrency}, "
          f"{args.ws_clients} WebSocket clients, {mode})\n")
    print(f"- Python {platform.python_version()}, {platform.system()} {platform.release()}, {platform.machine()}; "
          f"client and server on the same machine over loopback\n")
    print("| Metric | Value |")
    print("|---|---|")
    print(f"| HTTP orders/sec | {args.orders / http_elapsed:,.0f} |")
    print(f"| HTTP latency p50 | {p(0.50):.2f} ms |")
    print(f"| HTTP latency p99 | {p(0.99):.2f} ms |")
    print(f"| Trades produced | {trades:,} |")
    print(f"| WS messages per client (coalesced) | {counters[0]['messages']:,} |")
    print(f"| WS trades received per client | {min(k['trades'] for k in counters):,} / {trades:,} |")
    if args.database_url:
        print(f"| Trades persisted to Postgres | {db_written:,} / {trades:,} |")
    print(f"| Extra time until WS + DB caught up | {drain * 1000:.0f} ms |")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    ap.add_argument("--orders", type=int, default=5_000)
    ap.add_argument("--concurrency", type=int, default=16)
    ap.add_argument("--ws-clients", type=int, default=5)
    asyncio.run(run(ap.parse_args()))


if __name__ == "__main__":
    main()
