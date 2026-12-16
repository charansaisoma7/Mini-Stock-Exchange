"""Batched, failure-tolerant persistence of trades to PostgreSQL.

Trades are appended to a bounded in-memory queue by the exchange service (a
plain ``deque`` append: never blocks matching). A background task drains it
in batches from a worker thread. If the database is unreachable, matching
continues, a warning is logged, the queue keeps the newest ``db_queue_max``
trades (oldest dropped, counted) and writes are retried with exponential
backoff. On shutdown the queue is flushed with a time limit.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from datetime import datetime
from typing import Any

from sqlalchemy import Engine

from app.config import Settings
from app.db import database

log = logging.getLogger("app.trade_writer")


class TradeWriter:
    """Owns the DB engine and the trade write queue."""

    def __init__(self, settings: Settings) -> None:
        """Prepare the writer; nothing connects until :meth:`connect_with_retry`."""
        self.settings = settings
        self.url = settings.sqlalchemy_url
        self.mode = "postgres" if self.url else "memory"
        self.state = "connecting" if self.url else "disabled"
        self.engine: Engine | None = None
        self._queue: deque[dict[str, Any]] = deque()
        self._wake = asyncio.Event()
        self._stopping = False
        self._task: asyncio.Task[None] | None = None
        self._schema_ready = False
        self._inflight = 0
        self.written = 0
        self.dropped = 0
        self.failures = 0
        self._last_drop_log = 0.0

    # ------------------------------------------------------------ queue side
    def enqueue(self, rows: list[dict[str, Any]]) -> None:
        """Queue trades for persistence. O(1), never awaits, never raises."""
        if self.mode != "postgres" or not rows:
            return
        self._queue.extend(rows)
        overflow = len(self._queue) - self.settings.db_queue_max
        if overflow > 0:
            for _ in range(overflow):
                self._queue.popleft()
            self.dropped += overflow
            now = time.monotonic()
            if now - self._last_drop_log > 10:
                self._last_drop_log = now
                log.warning("trade queue full, dropped oldest trades", extra={"dropped_total": self.dropped})
        if len(self._queue) >= self.settings.db_batch_size:
            self._wake.set()

    @property
    def queued(self) -> int:
        """Trades waiting to be written (including a batch currently in flight)."""
        return len(self._queue) + self._inflight

    # ------------------------------------------------------------ lifecycle
    async def connect_with_retry(self) -> bool:
        """Try to reach the DB for up to ``db_connect_timeout_s`` and create the schema.

        Returns True when the database is ready. Never raises.
        """
        if self.mode != "postgres":
            log.warning("DATABASE_URL not set: running in memory-only mode, trades are not persisted")
            return False
        assert self.url is not None
        self.engine = database.make_engine(self.url, self.settings.db_pool_size)
        deadline = time.monotonic() + self.settings.db_connect_timeout_s
        delay = 1.0
        attempt = 0
        while not self._stopping:
            attempt += 1
            try:
                await asyncio.to_thread(self._prepare_schema)
                self.state = "ok"
                log.info("database ready", extra={"attempt": attempt})
                return True
            except Exception as exc:  # noqa: BLE001 - any DB error means "not yet"
                self.state = "down"
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    log.warning("database not reachable at startup; continuing without it and retrying in background",
                                extra={"error": _short(exc)})
                    return False
                log.info("waiting for database", extra={"attempt": attempt, "error": _short(exc)})
                await asyncio.sleep(min(delay, remaining))
                delay = min(delay * 2, 8.0)
        return False

    def _prepare_schema(self) -> None:
        assert self.engine is not None
        database.ping(self.engine)
        if not self._schema_ready:
            database.create_schema(self.engine)
            self._schema_ready = True

    async def load_history(self, limit: int) -> tuple[list[dict[str, Any]], int]:
        """Return (last ``limit`` trades oldest-first, max persisted order id)."""
        if self.engine is None or self.state != "ok":
            return [], 0
        try:
            trades = await asyncio.to_thread(database.load_recent_trades, self.engine, limit)
            max_id = await asyncio.to_thread(database.max_order_id, self.engine)
            return trades, max_id
        except Exception as exc:  # noqa: BLE001
            log.warning("could not load trade history", extra={"error": _short(exc)})
            return [], 0

    def start(self) -> None:
        """Start the background flush loop (no-op in memory mode)."""
        if self.mode == "postgres" and self._task is None:
            self._task = asyncio.create_task(self._run(), name="trade-writer")

    async def _run(self) -> None:
        interval = self.settings.db_flush_interval_ms / 1000
        backoff = 1.0
        while not self._stopping:
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()
            while self._queue and not self._stopping:
                ok = await self._flush_one_batch()
                if not ok:
                    log.warning("database write failed; will retry", extra={"retry_in_s": backoff, "queued": len(self._queue)})
                    await self._sleep_unless_stopping(backoff)
                    backoff = min(backoff * 2, float(self.settings.db_retry_max_s))
                    break
                backoff = 1.0

    async def _flush_one_batch(self) -> bool:
        """Write up to one batch. On failure the batch goes back to the queue front."""
        assert self.engine is not None
        n = min(len(self._queue), self.settings.db_batch_size)
        batch = [self._queue.popleft() for _ in range(n)]
        self._inflight = n
        try:
            if not self._schema_ready or self.state != "ok":
                await asyncio.to_thread(self._prepare_schema)
            await asyncio.to_thread(database.insert_trades, self.engine, batch)
        except Exception as exc:  # noqa: BLE001
            self._queue.extendleft(reversed(batch))
            self._inflight = 0
            self.failures += 1
            if self.state != "down":
                log.warning("database unavailable", extra={"error": _short(exc)})
            self.state = "down"
            return False
        if self.state != "ok":
            log.info("database recovered", extra={"queued": len(self._queue)})
        self.state = "ok"
        self.written += n
        self._inflight = 0
        return True

    async def _sleep_unless_stopping(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while not self._stopping and time.monotonic() < end:
            await asyncio.sleep(min(0.25, end - time.monotonic()))

    async def stop(self, flush_timeout_s: float = 10.0) -> None:
        """Stop the loop and flush what is left (bounded by ``flush_timeout_s``)."""
        self._stopping = True
        self._wake.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        if self.mode == "postgres" and self.engine is not None and self._queue:
            deadline = time.monotonic() + flush_timeout_s
            while self._queue and time.monotonic() < deadline:
                if not await self._flush_one_batch():
                    await asyncio.sleep(0.5)
            if self._queue:
                log.warning("shutdown: trades not persisted", extra={"lost": len(self._queue)})
            else:
                log.info("shutdown: trade queue flushed", extra={"written_total": self.written})
        if self.engine is not None:
            self.engine.dispose()

    def stats(self) -> dict[str, Any]:
        """Persistence health for /api/stats."""
        return {
            "mode": self.mode,
            "state": self.state,
            "written": self.written,
            "queued": self.queued,
            "dropped": self.dropped,
            "failures": self.failures,
        }


def trade_row(buy_id: int, sell_id: int, price_cents: int, qty: int, taker_side: str, ts: datetime) -> dict[str, Any]:
    """Build one row for :func:`app.db.database.insert_trades`."""
    return {
        "buy_order_id": buy_id,
        "sell_order_id": sell_id,
        "price_cents": price_cents,
        "qty": qty,
        "taker_side": taker_side,
        "executed_at": ts,
    }


def _short(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}"
    return text.splitlines()[0][:300]
