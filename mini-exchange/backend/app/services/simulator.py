"""Simulated traders: market makers quoting around a drifting mid, plus noise traders.

All arithmetic is integer cents. The mid price follows a mean-reverting random
walk (pulled back toward ``sim_anchor_price_cents`` with a probability that
grows with the distance) and is clamped to ``[sim_min_price_cents,
sim_max_price_cents]``, so it can never run off to zero or infinity.

The simulator's resting orders are capped at ``sim_max_open_orders``: beyond
that, its oldest orders are cancelled, so memory cannot grow without bound.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections import OrderedDict

from app.config import Settings
from app.engine import CancelError
from app.services.exchange_service import ExchangeService

log = logging.getLogger("app.simulator")

SIM_CLIENT_ID = "sim-bot"
TICKS_PER_SEC = 20


class Simulator:
    """Background order generator. Start/stop at runtime."""

    def __init__(self, settings: Settings, service: ExchangeService) -> None:
        """Create a stopped simulator."""
        self.settings = settings
        self.service = service
        self.rng = random.Random(settings.sim_seed)
        lo, hi = settings.sim_min_price_cents, settings.sim_max_price_cents
        self.min_price = min(lo, hi)
        self.max_price = max(lo, hi)
        self.anchor = min(max(settings.sim_anchor_price_cents, self.min_price), self.max_price)
        self.mid = self.anchor
        self.rate = settings.sim_orders_per_sec
        self._open: OrderedDict[int, None] = OrderedDict()
        self._task: asyncio.Task[None] | None = None
        self.orders_sent = 0

    @property
    def running(self) -> bool:
        """True while the generator task is alive."""
        return self._task is not None and not self._task.done()

    def start(self) -> bool:
        """Start generating orders; returns False if already running."""
        if self.running:
            return False
        self._task = asyncio.create_task(self._run(), name="simulator")
        self.service.simulator_running = True
        log.info("simulator started", extra={"orders_per_sec": self.rate})
        return True

    async def stop(self) -> bool:
        """Stop generating orders (its resting orders stay in the book)."""
        if not self.running:
            self.service.simulator_running = False
            return False
        assert self._task is not None
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None
        self.service.simulator_running = False
        log.info("simulator stopped")
        return True

    async def _run(self) -> None:
        carry = 0
        while True:
            await asyncio.sleep(1 / TICKS_PER_SEC)
            carry += self.rate
            n, carry = divmod(carry, TICKS_PER_SEC)
            for _ in range(n):
                try:
                    await self.step()
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - a bad step must not kill the market
                    log.exception("simulator step failed")

    # ------------------------------------------------------------ one order
    def _drift(self) -> None:
        dev = self.mid - self.anchor
        step = self.rng.randint(-3, 3)
        max_dev = max(1, (self.max_price - self.min_price) // 4)
        if dev and self.rng.randint(1, max_dev) <= abs(dev):
            step += -self.rng.randint(1, 3) if dev > 0 else self.rng.randint(1, 3)
        self.mid = min(max(self.mid + step, self.min_price), self.max_price)

    def _qty(self) -> int:
        r = self.rng.randint(1, 100)
        if r <= 60:
            return self.rng.randint(1, 10)
        if r <= 90:
            return self.rng.randint(10, 50)
        return self.rng.randint(50, 200)

    async def step(self) -> None:
        """Send one simulated action: limit quote, market order or cancel."""
        self._drift()
        roll = self.rng.randint(1, 100)
        if roll <= 15 and self._open:
            await self._cancel_one(oldest=self.rng.randint(0, 1) == 0)
        elif roll <= 30:
            side = "buy" if self.rng.randint(0, 1) else "sell"
            await self._send(side, "market", self.rng.randint(1, 20), None)
        else:
            side = "buy" if self.rng.randint(0, 1) else "sell"
            if self.rng.randint(1, 100) <= 12:
                offset = -self.rng.randint(1, 8)  # aggressive: crosses the mid
            else:
                offset = self.rng.randint(1, 40)
            price = self.mid - offset if side == "buy" else self.mid + offset
            price = min(max(price, self.min_price), self.max_price)
            await self._send(side, "limit", self._qty(), price)

        while len(self._open) > self.settings.sim_max_open_orders:
            await self._cancel_one(oldest=True)

    async def _send(self, side: str, order_type: str, qty: int, price: int | None) -> None:
        res = await self.service.submit_order(side, order_type, qty, price, SIM_CLIENT_ID)
        self.orders_sent += 1
        if res["status"] in ("new", "partially_filled"):
            self._open[res["order_id"]] = None
        for t in res["trades"]:
            maker = t["sell_order_id"] if side == "buy" else t["buy_order_id"]
            if maker in self._open and not self.service.is_open(maker):
                del self._open[maker]

    async def _cancel_one(self, oldest: bool) -> None:
        if not self._open:
            return
        if oldest:
            oid, _ = self._open.popitem(last=False)
        else:
            keys = list(self._open.keys())
            oid = keys[self.rng.randrange(len(keys))]
            del self._open[oid]
        try:
            await self.service.cancel_order(oid, SIM_CLIENT_ID)
        except CancelError:
            pass  # filled by someone else in the meantime: fine
