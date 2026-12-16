"""The exchange service: the only owner of the order book.

* Serialises every engine call with an ``asyncio.Lock``.
* Assigns order ids and timestamps.
* Keeps a bounded in-memory trade tape and stats.
* Hands new trades to the DB write queue (non-blocking) and marks the
  WebSocket state dirty. A separate broadcaster task coalesces all changes
  into at most ``ws_max_broadcasts_per_sec`` messages per second.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from app.config import Settings
from app.db.database import to_iso
from app.engine import CancelError, OrderBook, OrderStatus, OrderType, Side
from app.services.trade_writer import TradeWriter, trade_row
from app.services.ws_manager import WSManager

log = logging.getLogger("app.exchange")

MAX_TRADES_PER_UPDATE = 500  # beyond this a burst is truncated and flagged


class NotOwnerError(Exception):
    """Raised when a client tries to cancel someone else's order."""


@dataclass(slots=True)
class _Meta:
    created_at: datetime


class ExchangeService:
    """Async facade over :class:`OrderBook`."""

    def __init__(self, settings: Settings, writer: TradeWriter, ws: WSManager) -> None:
        """Wire the service to its collaborators. Call :meth:`start` inside the event loop."""
        self.settings = settings
        self.writer = writer
        self.ws = ws
        self.book = OrderBook(terminal_memory=settings.terminal_order_memory)
        self.lock = asyncio.Lock()
        self._next_order_id = 1
        self._meta: dict[int, _Meta] = {}
        self._tape: deque[dict[str, Any]] = deque(maxlen=settings.tape_size)
        self._trade_seq = 0
        self._pending_trades: list[dict[str, Any]] = []
        self._pending_truncated = False
        self._dirty = False
        self._order_times: deque[int] = deque(maxlen=200_000)
        self.started_at = datetime.now(timezone.utc)
        self.orders_total = 0
        self.trades_total = 0
        self.volume_total = 0
        self.last_price_cents: int | None = None
        self.broadcasts = 0
        self._tasks: list[asyncio.Task[None]] = []
        self.simulator_running: bool = False  # updated by Simulator

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        """Start the broadcaster and pinger tasks."""
        self._tasks.append(asyncio.create_task(self._broadcaster(), name="ws-broadcaster"))
        self._tasks.append(asyncio.create_task(self._pinger(), name="ws-pinger"))

    async def stop(self) -> None:
        """Cancel background tasks."""
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._tasks.clear()

    def load_history(self, trades: list[dict[str, Any]], max_order_id: int) -> None:
        """Seed the tape with persisted trades and keep order ids unique across restarts."""
        self._next_order_id = max(self._next_order_id, max_order_id + 1)
        if not trades:
            return
        older = []
        for t in trades:
            self._trade_seq += 1
            older.append({
                "seq": self._trade_seq,
                "buy_order_id": int(t["buy_order_id"]),
                "sell_order_id": int(t["sell_order_id"]),
                "price_cents": int(t["price_cents"]),
                "qty": int(t["qty"]),
                "taker_side": t.get("taker_side") or "buy",
                "ts": to_iso(t["executed_at"]),
            })
        current = list(self._tape)
        self._tape.clear()
        self._tape.extend(older + current)
        if self.last_price_cents is None:
            self.last_price_cents = older[-1]["price_cents"]
        self._dirty = True

    # ------------------------------------------------------------ commands
    async def submit_order(
        self,
        side: str,
        order_type: str,
        qty: int,
        price_cents: int | None,
        client_id: str,
    ) -> dict[str, Any]:
        """Run one order through the engine and publish the results."""
        async with self.lock:
            order_id = self._next_order_id
            self._next_order_id += 1
            now = datetime.now(timezone.utc)
            result = self.book.submit(order_id, Side(side), OrderType(order_type), qty, price_cents, client_id)
            self.orders_total += 1
            self._order_times.append(time.monotonic_ns())

            ts = to_iso(now)
            trades_out: list[dict[str, Any]] = []
            rows: list[dict[str, Any]] = []
            for t in result.trades:
                self._trade_seq += 1
                d = {
                    "seq": self._trade_seq,
                    "buy_order_id": t.buy_order_id,
                    "sell_order_id": t.sell_order_id,
                    "price_cents": t.price_cents,
                    "qty": t.qty,
                    "taker_side": t.taker_side.value,
                    "ts": ts,
                }
                trades_out.append(d)
                rows.append(trade_row(t.buy_order_id, t.sell_order_id, t.price_cents, t.qty, t.taker_side.value, now))
                self.volume_total += t.qty
                if self.book.get_order(t.maker_order_id) is None:
                    self._meta.pop(t.maker_order_id, None)
            if trades_out:
                self.trades_total += len(trades_out)
                self.last_price_cents = trades_out[-1]["price_cents"]
                self._tape.extend(trades_out)
                self._pending_trades.extend(trades_out)
                if len(self._pending_trades) > MAX_TRADES_PER_UPDATE:
                    del self._pending_trades[: len(self._pending_trades) - MAX_TRADES_PER_UPDATE]
                    self._pending_truncated = True
                self.writer.enqueue(rows)
            if result.status in (OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED):
                self._meta[order_id] = _Meta(now)
            self._dirty = True

        return {
            "order_id": order_id,
            "status": result.status.value,
            "side": side,
            "type": order_type,
            "qty": qty,
            "price_cents": price_cents,
            "filled_qty": result.filled_qty,
            "remaining_qty": result.remaining_qty,
            "trades": trades_out,
            "created_at": ts,
        }

    async def cancel_order(self, order_id: int, client_id: str | None) -> dict[str, Any]:
        """Cancel a resting order owned by ``client_id``.

        Raises:
            CancelError: unknown / filled / already cancelled / market order.
            NotOwnerError: the order belongs to another client.
        """
        async with self.lock:
            live = self.book.get_order(order_id)
            if live is not None and client_id is not None and live.client_id != client_id:
                raise NotOwnerError(f"order {order_id} belongs to another client")
            order = self.book.cancel(order_id)
            self._meta.pop(order_id, None)
            self._dirty = True
        return {
            "order_id": order_id,
            "status": OrderStatus.CANCELLED.value,
            "filled_qty": order.filled_qty,
            "cancelled_qty": order.remaining,
        }

    # ------------------------------------------------------------ queries
    def is_open(self, order_id: int) -> bool:
        """True if the order is resting in the book."""
        return self.book.get_order(order_id) is not None

    def open_orders(self, client_id: str) -> list[dict[str, Any]]:
        """Live resting orders for one client, newest first."""
        out = []
        for o in self.book.open_orders():
            if o.client_id != client_id:
                continue
            meta = self._meta.get(o.order_id)
            out.append({
                "order_id": o.order_id,
                "side": o.side.value,
                "type": o.order_type.value,
                "price_cents": o.price_cents,
                "qty": o.qty,
                "filled_qty": o.filled_qty,
                "remaining_qty": o.remaining,
                "status": (OrderStatus.PARTIALLY_FILLED if o.filled_qty else OrderStatus.NEW).value,
                "created_at": to_iso(meta.created_at) if meta else None,
            })
        out.sort(key=lambda d: -d["order_id"])
        return out

    def book_snapshot(self, depth: int | None = None) -> dict[str, Any]:
        """Aggregated top-of-book levels plus spread and mid (integer cents)."""
        depth = depth or self.settings.book_depth
        bids = [{"price_cents": l.price_cents, "qty": l.qty, "orders": l.orders} for l in self.book.depth(Side.BUY, depth)]
        asks = [{"price_cents": l.price_cents, "qty": l.qty, "orders": l.orders} for l in self.book.depth(Side.SELL, depth)]
        best_bid = bids[0]["price_cents"] if bids else None
        best_ask = asks[0]["price_cents"] if asks else None
        spread = best_ask - best_bid if best_bid is not None and best_ask is not None else None
        mid = (best_bid + best_ask) // 2 if spread is not None else None  # floor, integer cents
        return {
            "symbol": self.settings.symbol,
            "bids": bids,
            "asks": asks,
            "best_bid_cents": best_bid,
            "best_ask_cents": best_ask,
            "spread_cents": spread,
            "mid_cents": mid,
        }

    def recent_trades(self, limit: int) -> list[dict[str, Any]]:
        """Newest ``limit`` trades, oldest first."""
        tape = list(self._tape)
        return tape[-limit:]

    def orders_per_sec(self) -> int:
        """Orders accepted per second over the last 5 seconds (integer)."""
        cutoff = time.monotonic_ns() - 5_000_000_000
        times = self._order_times
        while times and times[0] < cutoff:
            times.popleft()
        return len(times) // 5

    def stats(self) -> dict[str, Any]:
        """Counters for the dashboard."""
        return {
            "symbol": self.settings.symbol,
            "last_price_cents": self.last_price_cents,
            "orders_total": self.orders_total,
            "orders_per_sec": self.orders_per_sec(),
            "trades_total": self.trades_total,
            "volume_total": self.volume_total,
            "open_orders": self.book.open_order_count,
            "ws_clients": self.ws.count,
            "simulator_running": self.simulator_running,
            "uptime_s": int((datetime.now(timezone.utc) - self.started_at).total_seconds()),
            "db": self.writer.stats(),
        }

    def snapshot_message(self) -> str:
        """Full state sent to a newly connected WebSocket client."""
        return json.dumps({
            "type": "snapshot",
            "book": self.book_snapshot(),
            "trades": self.recent_trades(50),
            "stats": self.stats(),
        }, separators=(",", ":"))

    # ------------------------------------------------------------ background
    async def _broadcaster(self) -> None:
        """Coalesce changes into at most N updates per second."""
        interval = 1 / self.settings.ws_max_broadcasts_per_sec
        stats_every = self.settings.ws_max_broadcasts_per_sec  # also refresh stats ~1/s when idle
        tick = 0
        while True:
            await asyncio.sleep(interval)
            tick += 1
            if not self._dirty and tick % stats_every:
                continue
            if self.ws.count == 0:
                self._pending_trades.clear()
                self._dirty = False
                continue
            try:
                msg = json.dumps({
                    "type": "update",
                    "book": self.book_snapshot(),
                    "trades": self._pending_trades,
                    "trades_truncated": self._pending_truncated,
                    "stats": self.stats(),
                }, separators=(",", ":"))
                self._pending_trades = []
                self._pending_truncated = False
                self._dirty = False
                self.ws.publish(msg)
                self.broadcasts += 1
            except Exception:  # noqa: BLE001 - never let the broadcaster die
                log.exception("broadcast failed")

    async def _pinger(self) -> None:
        """Application-level keepalive so idle proxies do not cut sockets."""
        while True:
            await asyncio.sleep(self.settings.ws_ping_interval_s)
            self.ws.publish(json.dumps({"type": "ping", "ts": to_iso(datetime.now(timezone.utc))}))


__all__ = ["CancelError", "ExchangeService", "NotOwnerError"]
