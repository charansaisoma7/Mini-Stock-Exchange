# Benchmark results

All numbers below were **measured**, not estimated, on 2026-12-16. Re-run them
on your own machine with the commands shown; expect different absolute values.

## Machine

| | |
|---|---|
| CPU | Intel Core i7-1255U (laptop, hybrid: 2 performance + 8 efficiency cores, 12 threads) |
| RAM | 16 GB |
| OS | Windows 11 Home (Python's `platform` reports "Windows 10") , "Balanced" power plan |
| Python | CPython 3.11.18 |
| PostgreSQL | 16.2, running locally on the same machine |
| HTTP stack | uvicorn 0.57.0 (pure-Python `h11` parser, default asyncio loop: no uvloop/httptools), 1 worker |

## 1. Matching engine alone

```bash
cd backend && python -m benchmarks.bench_engine        # 1,000,000 operations, seed 42
```

Pre-generated stream of 1,000,000 operations: 699,755 limit, 149,914 market,
150,331 cancel (87,296 of the cancels target orders that had already filled,
which exercises the error path). Prices drift around $100.00 so most limit
orders land within a few ticks of each other.

| Metric | Run 1 | Run 2 | Run 3 | Run 4 |
|---|---|---|---|---|
| Throughput (operations/sec) | 73,813 | 75,421 | 74,483 | 76,833 |
| Trades/sec | 54,387 | 55,572 | 54,881 | 56,613 |
| Latency p50 per operation | 11.30 µs | 11.20 µs | 11.10 µs | 10.70 µs |
| Latency p99 per operation | 44.20 µs | 44.30 µs | 44.10 µs | 42.30 µs |

Run 1 in full: 736,826 trades, 13.55 s wall time, p99.9 159.70 µs, max
223,970 µs (a single outlier: garbage collection or OS scheduling).

**Variance note:** one earlier run on the same machine measured **185,378
operations/sec** (136,591 trades/sec, p50 3.70 µs, p99 21.00 µs). The most
likely explanation is that the process ran on a performance core for that run
and on an efficiency core afterwards; Windows decides this. The table above
is the stable, reproducible figure; treat ~75k ops/sec as the conservative
number for this laptop.

## 2. End to end: HTTP API + WebSocket fan-out + PostgreSQL batching

```bash
cd backend
python -m benchmarks.bench_e2e --database-url postgresql://USER@HOST:PORT/DB   # with Postgres
python -m benchmarks.bench_e2e --database-url ""                               # memory-only
```

The script starts its own server (1 worker, simulator and rate limiter off),
connects 5 WebSocket clients, and sends 5,000 orders (80% limit, 20% market)
from 16 client threads over loopback. It then waits until every client has
received every trade over the WebSocket and every trade is in Postgres.

| Metric | PostgreSQL (batched writes) | Memory-only |
|---|---|---|
| HTTP orders/sec | 729 | 783 |
| HTTP latency p50 | 19.21 ms | 18.39 ms |
| HTTP latency p99 | 52.76 ms | 38.84 ms |
| Trades produced | 2,543 | 2,538 |
| WebSocket messages per client (coalesced) | 145 | 135 |
| Trades received per WebSocket client | 2,543 / 2,543 | 2,538 / 2,538 |
| Trades persisted to Postgres | 2,543 / 2,543 | n/a |
| Extra time until WebSocket and DB caught up after the last response | 411 ms | 16 ms |

## What the numbers say

* **Matching is not the bottleneck.** The engine alone handles roughly 75,000
  operations per second (about 11 µs each). Through the full stack the same
  machine handles about 730 orders per second: **about 100 times fewer**. The
  time goes to HTTP parsing, JSON, Pydantic validation, the ASGI stack and the
  loopback network, all in one Python process, not to the order book.
* **Persistence stays off the hot path.** Turning Postgres on changed HTTP
  throughput by under 10% (729 vs 783 orders/sec, within run-to-run noise on
  this laptop) because trades only go into an in-memory queue during
  matching; a background task writes them in batches. All 2,543 trades were in
  Postgres about 0.4 s after the last order was acknowledged.
* **Coalescing works.** 2,543 trades reached each WebSocket client in about
  145 messages instead of 2,543+, while no trade was lost.
* On a real deployment (Render free tier: shared CPU, real network round
  trips of tens of milliseconds) the network and the small instance dominate
  even more; the engine would still be idle most of the time.
* A first version of the end-to-end script used httpx's async client and
  measured only ~140 orders/sec. Investigation showed that client topped out
  near 150 requests/sec on Windows even against `/health`, so it was measuring
  the client, not the server. The script now uses one sync client per thread.
