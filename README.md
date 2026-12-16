<p align="center">
  <img src="docs/hero.svg" alt="Mini Stock Exchange: animated order book, price line and trade flashes" width="100%">
</p>

<p align="center">
  <img src="docs/tagline.svg" alt="Price-time priority · integer cents · live order book · batched Postgres" width="720">
</p>

<p align="center">
  <a href="https://github.com/charansaisoma7/Mini-Stock-Exchange/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/charansaisoma7/Mini-Stock-Exchange/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Python 3.11" src="https://img.shields.io/badge/python-3.11-3776AB?logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-0.168-009688?logo=fastapi&logoColor=white">
  <img alt="React 18" src="https://img.shields.io/badge/React-18-61DAFB?logo=react&logoColor=black">
  <img alt="PostgreSQL" src="https://img.shields.io/badge/PostgreSQL-16%20%7C%2018-4169E1?logo=postgresql&logoColor=white">
  <img alt="Docker" src="https://img.shields.io/badge/Docker-multi--stage-2496ED?logo=docker&logoColor=white">
  <a href="https://mini-stock-exchange-wv8y.onrender.com"><img alt="Live demo on Render" src="https://img.shields.io/badge/live%20demo-Render-46E3B7?logo=render&logoColor=black"></a>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-green"></a>
</p>

**Mini Stock Exchange is a small but complete stock exchange: a price-time priority matching engine with a live order book, trade tape, simulated traders, PostgreSQL trade history and real benchmarks, deployable to Render's free tier in one click.**

> **Live demo:** [mini-stock-exchange-wv8y.onrender.com](https://mini-stock-exchange-wv8y.onrender.com). It runs on Render's free tier, which sleeps when idle, so the first visit can take up to a minute; the order book then starts fresh while trade history is reloaded from PostgreSQL.
>
> **Simulation only.** No real money, securities or market data. Educational project; not investment advice.

<!-- Screen recording placeholder: see "Recording the demo GIF" below, then replace this comment with
<p align="center"><img src="docs/demo.gif" alt="Mini Stock Exchange in action" width="100%"></p> -->

## Features

- **Exact matching rules**: price-time priority with two heaps, limit and market orders, partial fills on both sides, trades always at the resting price, lazy O(1) cancellation.
- **Proven correct**: 1,000 random sequences × 300 orders replayed through the fast engine *and* a deliberately slow reference engine; every trade and the final book must match.
- **Integer cents everywhere**: engine, API (`StrictInt`), and database (`BIGINT`). Floats are rejected with a clear 422.
- **Live UI**: order book with depth bars, spread and mid, trade tape with flash animation, price chart, order ticket, "my open orders" with cancel, connection status dot, toasts, skeletons and a cold-start banner. Works on phones.
- **WebSocket fan-out that can't stall the engine**: coalesced to at most 20 updates/s, per-client bounded queues, slow or dead clients dropped, keepalive pings, client auto-reconnect with exponential backoff.
- **Persistence off the hot path**: trades are queued in memory and written to PostgreSQL in batches; if the DB goes down, matching keeps going and the backlog is written when it returns.
- **Always-on market**: market-maker and noise-trader bots auto-start on boot around a mean-reverting mid price, with a cap on their resting orders.
- **Production touches**: pinned dependencies, structured JSON logs, graceful shutdown that flushes the trade queue, per-IP rate limiting, multi-stage Docker image running as non-root, GitHub Actions CI, Render Blueprint.

## How matching works

1. **Price priority.** Bids are matched highest first, asks lowest first.
2. **Time priority.** At the same price, the order that arrived first fills first. A partially filled resting order keeps its place.
3. **Limit orders** trade only at their price or better. Whatever is left rests in the book.
4. **Market orders** take the best available prices immediately. Any unfilled remainder is **dropped**, never stored (a market order has no price to rest at).
5. **Trade price = resting order's price**, never the incoming order's price.
6. **Cancel** marks the order inactive and removes it from the index and price-level totals in O(1); its heap entry is discarded lazily when it reaches the top. Cancelling an unknown, filled or already-cancelled order returns a clear error (404 / 409).
7. **Self-trades are allowed.** This is a single-user-friendly simulation, so a client can trade against its own resting order. Real venues usually prevent this (self-trade prevention); see Future work.

### Worked example

<p align="center"><img src="docs/matching-example.svg" alt="Animated worked example: a buy order eating through three asks" width="100%"></p>

The book holds three sell orders. A **BUY LIMIT 8 @ $100.20** arrives:

| Step | Resting order hit | Why this one | Trade | Buy remaining |
|---|---|---|---|---|
| 1 | #1: 3 @ $100.10, arrived 09:00:01 | best price, oldest at that price | **3 @ $100.10** | 5 |
| 2 | #2: 2 @ $100.10, arrived 09:00:04 | same price, next in time | **2 @ $100.10** | 3 |
| 3 | #3: 5 @ $100.20, arrived 09:00:02 | next price level (arrived before #2, but worse price) | **3 @ $100.20** | 0, filled |

Average price $100.1375, never above the $100.20 limit. Order #3 stays in the book with 2 left and keeps its time priority. This exact scenario is a unit test (`test_readme_worked_example`).

```mermaid
flowchart TD
    A[Incoming order] --> V{Valid?<br/>integer qty and cents}
    V -- no --> R[422 with a clear message]
    V -- yes --> T{Opposite side empty?}
    T -- yes --> E
    T -- no --> P[Peek best resting order<br/>top of the opposite heap]
    P --> C{Cancelled?}
    C -- yes --> X[Pop it lazily] --> T
    C -- no --> L{Limit order and price<br/>worse than its limit?}
    L -- yes --> E
    L -- no --> F[Trade min of both quantities<br/>at the RESTING price]
    F --> D{Resting order filled?}
    D -- yes --> Y[Pop it, drop from index] --> Q
    D -- no --> Q{Incoming filled?}
    Q -- no --> T
    Q -- yes --> Z[Status: filled]
    E{Quantity left?} -- no --> Z
    E -- yes, limit --> RS[Rest in book<br/>keeps arrival sequence]
    E -- yes, market --> DR[Drop remainder<br/>status: expired]
```

## Architecture

```mermaid
flowchart LR
    subgraph Browser
        UI[React SPA<br/>order book, tape, chart, ticket]
    end
    subgraph Render[Render web service: one Docker container, ONE uvicorn worker]
        API[FastAPI REST<br/>/api/*, validation, rate limit]
        WS[WebSocket /ws<br/>per-client bounded queues]
        SVC[ExchangeService<br/>asyncio.Lock, ids, timestamps]
        ENG[(OrderBook engine<br/>pure Python, two heaps)]
        BC[Broadcaster<br/>coalesce to 20 per s]
        TW[TradeWriter<br/>bounded queue, batches, retry]
        SIM[Simulator bots]
        STATIC[Static SPA<br/>/assets + index.html fallback]
    end
    PG[(PostgreSQL<br/>trades table)]

    UI -- HTTP --> API
    UI <-- live updates --> WS
    UI -- GET / --> STATIC
    API --> SVC
    SIM --> SVC
    SVC --> ENG
    SVC -- mark dirty --> BC --> WS
    SVC -- enqueue trades, non-blocking --> TW
    TW -- batched INSERT, off the hot path --> PG
```

The matching path is `HTTP request → validation → lock → engine → enqueue → response`. It never waits on the database or on a socket.

## Tech stack

| Layer | Choice |
|---|---|
| Engine | Pure Python 3.11, `heapq`, fully type-hinted, no I/O imports |
| API | FastAPI 0.168, Pydantic v2 (strict ints, `extra="forbid"`), uvicorn |
| Real time | FastAPI WebSockets, coalescing broadcaster |
| Persistence | PostgreSQL, SQLAlchemy 2.1, psycopg 3 (binary) |
| Frontend | React 18, Vite 8, lightweight-charts 5, plain CSS |
| Tests | pytest, pytest-asyncio, httpx, Node's built-in test runner |
| Delivery | Multi-stage Docker, GitHub Actions, Render Blueprint |

## Quick start

<details open>
<summary><b>Docker Compose (app + PostgreSQL)</b></summary>

```bash
docker compose up --build
# open http://localhost:8000
python scripts/smoke_test.py --base-url http://localhost:8000 \
  --database-url postgresql://exchange:exchange@localhost:5432/exchange
```
</details>

<details>
<summary><b>Manual (no Docker)</b></summary>

Requirements: Python 3.11+, Node 20.19+ (22 LTS recommended). PostgreSQL is optional: without `DATABASE_URL` the app runs in memory-only mode.

```bash
# 1. frontend build (FastAPI serves frontend/dist automatically)
cd frontend
npm ci
npm run build
cd ..

# 2. backend
cd backend
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
# optional: export DATABASE_URL=postgres://user:pass@localhost:5432/exchange
uvicorn app.main:app --port 8000 --workers 1
# open http://localhost:8000   (API docs: http://localhost:8000/api/docs)
```

Frontend hot reload: keep uvicorn running on :8000 and run `npm run dev` in `frontend/` (Vite on :5173 proxies `/api`, `/ws` and `/health`).
</details>

## Configuration

Every tunable is an environment variable (see [`.env.example`](.env.example)). Prices are integer cents.

<details>
<summary><b>All environment variables</b></summary>

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `10000` (Docker CMD) | Port uvicorn binds on `0.0.0.0`. Render sets it. |
| `DATABASE_URL` | unset | Postgres URL. `postgres://` and `postgresql://` are normalised to `postgresql+psycopg://`. Unset = memory-only mode. |
| `SYMBOL` | `DEMO` | Symbol shown in the UI and API. |
| `LOG_LEVEL` | `INFO` | Python log level. |
| `LOG_JSON` | `true` | One JSON object per log line. |
| `STATIC_DIR` | auto | Built SPA directory. Docker sets `/app/static`; otherwise `backend/app/static` or `frontend/dist`. |
| `DB_CONNECT_TIMEOUT_S` | `60` | How long startup keeps retrying the DB before carrying on without it (it keeps retrying in the background). |
| `DB_POOL_SIZE` | `3` | SQLAlchemy pool size (`pool_pre_ping` on). |
| `DB_BATCH_SIZE` | `200` | Max trades per INSERT batch; a full batch triggers an immediate flush. |
| `DB_FLUSH_INTERVAL_MS` | `500` | Flush interval for partial batches. |
| `DB_QUEUE_MAX` | `50000` | Bounded trade queue; oldest trades are dropped (and counted) beyond this while the DB is down. |
| `DB_RETRY_MAX_S` | `30` | Cap for exponential backoff between failed writes. |
| `BOOK_DEPTH` | `10` | Levels per side in WebSocket updates. |
| `TAPE_SIZE` | `200` | Trades kept in memory for the tape and `/api/trades`. |
| `TERMINAL_ORDER_MEMORY` | `100000` | Finished order ids remembered so cancel errors can say "filled" vs "unknown". |
| `WS_MAX_BROADCASTS_PER_SEC` | `20` | Coalescing rate for live updates. |
| `WS_PING_INTERVAL_S` | `20` | Server keepalive ping interval. |
| `WS_CLIENT_QUEUE_MAX` | `64` | Per-client outbound queue; a client that falls this far behind is dropped. |
| `WS_MAX_CLIENTS` | `500` | Connection cap (close code 1013 beyond it). |
| `WS_SEND_TIMEOUT_S` | `5` | A send slower than this drops the client. |
| `RATE_LIMIT_ENABLED` | `true` | Per-IP token bucket on order and simulator endpoints. |
| `RATE_LIMIT_PER_SEC` | `5` | Sustained requests per second per IP. |
| `RATE_LIMIT_BURST` | `20` | Burst size per IP. |
| `SIM_AUTOSTART` | `true` | Start the bots on boot so visitors always see a live market. |
| `SIM_ORDERS_PER_SEC` | `8` | Bot actions per second. |
| `SIM_MAX_OPEN_ORDERS` | `300` | Cap on bot resting orders; the oldest are cancelled beyond it. |
| `SIM_ANCHOR_PRICE_CENTS` | `10000` | Price the mid reverts towards ($100.00). |
| `SIM_MIN_PRICE_CENTS` / `SIM_MAX_PRICE_CENTS` | `5000` / `20000` | Hard clamp for the mid. |
| `SIM_SEED` | unset | Fix the bots' random seed. |
| `SIM_ALLOW_REMOTE_CONTROL` | `true` | Allow the UI toggle / `POST /api/simulator/{start,stop}`. |
</details>

## API reference

Interactive docs at `/api/docs`. All bodies are JSON; all prices are integer cents.

<details>
<summary><b>Endpoints with curl examples</b></summary>

```bash
BASE=http://localhost:8000

# Health (instant, never touches the DB)
curl $BASE/health                       # {"status":"ok"}

# Limit order (price_cents required)
curl -X POST $BASE/api/orders -H 'Content-Type: application/json' \
  -d '{"side":"buy","type":"limit","qty":10,"price_cents":10025,"client_id":"alice"}'

# Market order (price_cents forbidden)
curl -X POST $BASE/api/orders -H 'Content-Type: application/json' \
  -d '{"side":"sell","type":"market","qty":5,"client_id":"alice"}'

# Cancel (client_id must be the owner)
curl -X DELETE "$BASE/api/orders/42?client_id=alice"

# My open orders
curl "$BASE/api/orders?client_id=alice"

# Aggregated book, recent trades, stats
curl "$BASE/api/book?depth=10"
curl "$BASE/api/trades?limit=50"
curl $BASE/api/stats

# Simulator
curl -X POST $BASE/api/simulator/stop
curl -X POST $BASE/api/simulator/start
```

`POST /api/orders` → `201`

```json
{
  "order_id": 1043, "status": "partially_filled", "side": "buy", "type": "limit",
  "qty": 10, "price_cents": 10025, "filled_qty": 4, "remaining_qty": 6,
  "trades": [{"seq": 311, "buy_order_id": 1043, "sell_order_id": 1001,
              "price_cents": 10020, "qty": 4, "taker_side": "buy", "ts": "2026-12-16T10:11:12.345Z"}],
  "created_at": "2026-12-16T10:11:12.345Z"
}
```

`status` is one of `new`, `partially_filled` (resting), `filled`, `expired` (market order remainder dropped).

| Situation | Code | Body `error` |
|---|---|---|
| Bad input (float price, qty 0 or > 10,000, price > 10,000,000, unknown field, price on market order...) | 422 | `validation_error` with a readable `message` |
| Cancel an unknown order | 404 | `order_unknown` |
| Cancel a filled / cancelled / market order | 409 | `order_filled` / `order_cancelled` / `order_expired` |
| Cancel someone else's order | 403 | `not_owner` |
| Too many requests from one IP | 429 | `rate_limited` |

Example 422: `{"error":"validation_error","message":"price_cents: Input should be a valid integer","details":[...]}`
</details>

## WebSocket messages

Connect to `/ws` (the client builds `ws://` or `wss://` from `window.location`). Server → client:

<details>
<summary><b>Message formats</b></summary>

```jsonc
// once, on connect
{"type": "snapshot",
 "book":   {"symbol": "DEMO", "bids": [{"price_cents": 10020, "qty": 12, "orders": 2}], "asks": [...],
            "best_bid_cents": 10020, "best_ask_cents": 10023, "spread_cents": 3, "mid_cents": 10021},
 "trades": [/* last 50 trades, oldest first, same shape as the REST API */],
 "stats":  {"last_price_cents": 10021, "orders_per_sec": 8, "trades_total": 1234, "db": {"state": "ok", ...}, ...}}

// at most WS_MAX_BROADCASTS_PER_SEC times per second, only when something changed
// (plus about once per second with fresh stats)
{"type": "update", "book": {...top 10 per side...}, "trades": [/* new since last update */],
 "trades_truncated": false, "stats": {...}}

// every WS_PING_INTERVAL_S seconds
{"type": "ping", "ts": "2026-12-16T10:11:12.345Z"}
```

Client → server: `{"type": "ping"}` (answered with `{"type": "pong"}`). The client sends one every 20 s and reconnects with exponential backoff (1 s → 30 s, jittered) if nothing arrives for 50 s.
</details>

## Running tests

```bash
cd backend && python -m pytest -q             # 108 tests incl. 1,000 x 300 differential sequences
TEST_DATABASE_URL=postgresql://user:pass@localhost:5432/db python -m pytest -q   # + real Postgres test
cd frontend && npm test                       # decimal-safe price parsing
python scripts/smoke_test.py --base-url http://localhost:8000   # against a running server
```

The differential test (`tests/test_differential.py`) uses fixed seeds, so any failure reproduces with `run_sequence(seed)`. During development it was checked against injected bugs (trading at the incoming price, reversed time priority, resting market leftovers, skipping lazy deletion): each one failed 100 of 100 seeds.

## Benchmarks

Measured on an Intel Core i7-1255U laptop, Windows 11, CPython 3.11.18, PostgreSQL 16 on the same machine. Full details, all runs and caveats: [`backend/benchmarks/results.md`](backend/benchmarks/results.md).

| Benchmark | Result |
|---|---|
| Engine alone, 1,000,000 operations (`bench_engine.py`) | **73,813–76,833 ops/s** over 4 runs (54–57k trades/s), p50 ≈ 11 µs, p99 ≈ 44 µs per operation |
| Full stack: HTTP + 5 WebSocket clients + batched Postgres (`bench_e2e.py`) | **729 orders/s**, p50 19.21 ms, p99 52.76 ms; 2,543 / 2,543 trades delivered to every socket in 145 coalesced messages and persisted |
| Same, memory-only | 783 orders/s, p50 18.39 ms, p99 38.84 ms |

**Matching is not the bottleneck.** The engine is about 100 times faster than the HTTP path around it: the time goes to HTTP parsing, JSON, validation and the network. Batching keeps PostgreSQL off the hot path, so turning persistence on costs under 10% throughput.

## Deploy to Render

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/charansaisoma7/Mini-Stock-Exchange)

1. Push this repository to GitHub (public or private).
2. Open the [Render dashboard](https://dashboard.render.com) → **New** → **Blueprint**.
3. Select the repository. Render reads [`render.yaml`](render.yaml): one free Docker web service and one free PostgreSQL database, wired via `DATABASE_URL`.
4. Click **Apply** and wait for the Docker build (a few minutes the first time).
5. Open the service URL. `/health` is the health check; the bots start automatically.

Things to know about the free tier (checked against Render's docs on 2026-12-16; terms change, so re-check [render.com/docs/free](https://render.com/docs/free)):

- **Free web services spin down after 15 minutes without traffic.** The next request wakes them, which takes about a minute. The UI shows a "waking up the server" banner meanwhile.
- **The order book is in memory, so it resets on every restart, deploy or spin-down.** Trades in PostgreSQL persist, and the last 50 are reloaded into the tape on boot.
- **Free Render Postgres databases expire 30 days after creation** (then a 14-day grace period to upgrade before deletion), have 1 GB of storage, no backups, and only one free database is allowed per workspace.

<details>
<summary><b>Troubleshooting</b></summary>

| Symptom | Likely cause | Fix |
|---|---|---|
| Build fails at `npm ci` | `package-lock.json` missing or out of sync | Commit `frontend/package-lock.json`; run `npm install` locally and commit the result. |
| Build fails at `pip install` | Edited `requirements.txt` with an unavailable version | Revert to the pinned file or pin versions that exist for Python 3.11 on Linux. |
| Health check fails / deploy never goes live | App not listening on `$PORT` or on `127.0.0.1` | Keep the Dockerfile `CMD` (binds `0.0.0.0:${PORT:-10000}`); `healthCheckPath` must be `/health`. Check the deploy logs for a Python traceback. |
| WebSocket keeps reconnecting | Instance restarted or spun down; page opened over `http` with a proxy forcing `https` | It reconnects automatically with backoff. Use the `https://` URL so the client uses `wss://`. Make sure you did not add workers (state lives in one process). |
| `db: down` in the header, DB connection errors in logs | Database still provisioning, expired free database, or wrong `DATABASE_URL` | Matching keeps working; trades are queued and written when the DB is back. Check the database status in Render, and that `DATABASE_URL` comes from `fromDatabase` in `render.yaml`. |
| Blank page | Frontend build missing from the image, or a cached old `index.html` | Check the build log for `vite build`; `GET /` should return HTML. Hard-refresh the browser. `/health` and `/api/stats` should still answer. |
| `429 rate limit exceeded` | More than 5 orders/s from one IP | Slow down, or raise `RATE_LIMIT_PER_SEC` / `RATE_LIMIT_BURST`. |
| Order book empty after a while | Bots stopped by a visitor | Click "Bots on" or `POST /api/simulator/start`. Set `SIM_ALLOW_REMOTE_CONTROL=false` to prevent it. |
</details>

## Project structure

<details>
<summary><b>Tree</b></summary>

```text
mini-stock-exchange/
├── backend/
│   ├── app/
│   │   ├── main.py              FastAPI app, lifespan, errors, SPA serving
│   │   ├── config.py            pydantic-settings, DATABASE_URL normalisation
│   │   ├── logging_setup.py     JSON logs
│   │   ├── engine/              order_book.py, models.py   (pure Python)
│   │   ├── reference/           slow_engine.py             (reference for tests)
│   │   ├── services/            exchange_service.py, ws_manager.py, trade_writer.py,
│   │   │                        simulator.py, rate_limit.py
│   │   ├── api/                 routes.py, schemas.py
│   │   └── db/                  database.py, models.py
│   ├── tests/                   unit, regression, differential, API, WebSocket, persistence
│   ├── benchmarks/              bench_engine.py, bench_e2e.py, results.md
│   ├── requirements.txt         pinned runtime deps
│   └── requirements-dev.txt     pinned test deps
├── frontend/                    React 18 + Vite (package-lock.json committed)
├── docs/                        animated SVGs for this README
├── scripts/                     smoke_test.py, verify_all.sh
├── .github/workflows/ci.yml     tests, frontend build, Docker build + smoke test
├── Dockerfile                   node build stage → python:3.11-slim, non-root
├── docker-compose.yml           app + postgres for local runs
├── render.yaml                  Render Blueprint
└── .env.example                 every setting, documented
```
</details>

## Design decisions

<details open>
<summary><b>Why it is built this way</b></summary>

- **Integer cents.** `0.1 + 0.2 != 0.3` in binary floating point. Prices are `int` cents in the engine, `StrictInt` in the API (so `100.0` is rejected, not silently coerced) and `BIGINT` in Postgres. Dollars exist only in the UI, and the price input is parsed as a string, not multiplied as a float.
- **Price-time heaps.** Two binary heaps keyed by `(price_key, sequence, order)` give O(log n) insert and O(1) access to the best order. `price_key = -price` turns Python's min-heap into a max-heap for bids. The arrival sequence breaks ties, so the oldest order wins and order objects are never compared.
- **Lazy cancellation.** Removing an item from the middle of a heap is O(n). Instead, cancel flags the order and updates the index and price-level totals in O(1); the dead entry is popped when it surfaces. To bound memory, a side's heap is rebuilt once its dead entries outnumber live ones (O(n), amortised O(1) per cancel).
- **Batched DB writes.** Writing each trade synchronously would put disk and network latency inside the matching path. Trades go to an in-memory queue and a background task writes them in batches from a worker thread. The queue is bounded, failures back off exponentially, and shutdown flushes what is left.
- **Single worker.** The order book lives in one process's memory. Two uvicorn workers would mean two independent books and orders that never meet. Scaling out would need a single sequencer process (see Future work), so the Dockerfile pins `--workers 1`.
- **Config over hard-coding.** Every limit and rate (simulator speed, batch size, queue size, depth, rate limits, broadcast rate) is an environment variable with a documented default.
- **Coalesced broadcasts.** Sending one message per order would let a burst of orders flood every browser. Changes mark the state dirty; a broadcaster sends at most 20 updates per second containing the new book and all new trades. Each client has its own bounded queue and sender task, so a slow phone cannot hold up anyone else, let alone the engine.
- **Health check without the DB.** `/health` answers immediately even while the database is connecting or down, so Render never kills a working matching engine because Postgres is slow.
</details>

## Recording the demo GIF

GitHub strips JavaScript, so a real recording is the best way to show the live UI:

1. Run the app (`docker compose up` or the manual steps) and open it in a browser window about 1280×720.
2. Record 10–15 seconds: bots trading, then place a limit order that crosses, then cancel one. Tools: [ScreenToGif](https://www.screentogif.com/) (Windows), [Kap](https://getkap.co/) (macOS), [Peek](https://github.com/phw/peek) (Linux).
3. Export at 12–15 fps and keep it under ~8 MB (for example `gifsicle -O3 --lossy=80 demo.gif -o docs/demo.gif`).
4. Save it as `docs/demo.gif` and uncomment the image line near the top of this README.

## Limitations

- One symbol, one process: the book is in memory and lost on restart (trades persist).
- No accounts, balances or authentication. `client_id` is an honour-system label stored in the browser.
- Self-trades are allowed. No stop orders, IOC/FOK flags or order amendments.
- The in-memory rate limiter and order state do not work across multiple instances.
- Free-tier hosting sleeps and has limited CPU; the first visit is slow.

## Future work

- Stop and stop-limit orders, IOC/FOK time-in-force, order amend.
- Multiple symbols, one book per symbol behind a router.
- FIX protocol gateway.
- Persistent order book recovery: event-source orders to Postgres (or a log) and replay on boot.
- Self-trade prevention, accounts and balances.
- A single sequencer process with read replicas for horizontal scale.

## License

[MIT](LICENSE). Simulation only: no real money, securities or market data.
