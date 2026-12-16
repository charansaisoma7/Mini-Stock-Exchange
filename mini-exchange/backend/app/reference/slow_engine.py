"""A deliberately slow, obviously correct reference matching engine.

It keeps one plain Python list of resting orders. For every incoming order it
re-sorts the opposite side by price-time priority and walks it from the top.
No heaps, no lazy deletion, no aggregates: just the rules written out
literally. The differential tests replay thousands of random sequences
through both engines and require identical trades and identical books.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.engine.models import CancelError, InvalidOrderError, OrderStatus, OrderType, Side


@dataclass
class _Resting:
    order_id: int
    side: Side
    price_cents: int
    remaining: int
    seq: int


class SlowEngine:
    """Reference engine with the same public surface as the parts of ``OrderBook`` tests use."""

    def __init__(self) -> None:
        """Create an empty reference book."""
        self.resting: list[_Resting] = []
        self.finished: dict[int, OrderStatus] = {}
        self.seq = 0

    def submit(
        self,
        order_id: int,
        side: Side,
        order_type: OrderType,
        qty: int,
        price_cents: int | None = None,
    ) -> tuple[OrderStatus, list[tuple[int, int, int, int]]]:
        """Process one order; return ``(status, [(buy_id, sell_id, price, qty), ...])``."""
        if isinstance(qty, bool) or not isinstance(qty, int) or qty < 1:
            raise InvalidOrderError("qty must be a positive integer")
        if order_type is OrderType.LIMIT and (
            isinstance(price_cents, bool) or not isinstance(price_cents, int) or price_cents < 1
        ):
            raise InvalidOrderError("limit price must be a positive integer")
        if order_type is OrderType.MARKET and price_cents is not None:
            raise InvalidOrderError("market orders have no price")

        self.seq += 1
        remaining = qty
        trades: list[tuple[int, int, int, int]] = []

        # Collect the opposite side and sort it by priority every single time.
        opposite = [r for r in self.resting if r.side is not side]
        if side is Side.BUY:
            opposite.sort(key=lambda r: (r.price_cents, r.seq))  # cheapest ask, then oldest
        else:
            opposite.sort(key=lambda r: (-r.price_cents, r.seq))  # highest bid, then oldest

        for r in opposite:
            if remaining == 0:
                break
            if order_type is OrderType.LIMIT:
                assert price_cents is not None
                if side is Side.BUY and r.price_cents > price_cents:
                    break
                if side is Side.SELL and r.price_cents < price_cents:
                    break
            fill = min(remaining, r.remaining)
            remaining -= fill
            r.remaining -= fill
            buy_id, sell_id = (order_id, r.order_id) if side is Side.BUY else (r.order_id, order_id)
            trades.append((buy_id, sell_id, r.price_cents, fill))  # resting price
            if r.remaining == 0:
                self.finished[r.order_id] = OrderStatus.FILLED

        self.resting = [r for r in self.resting if r.remaining > 0]

        if remaining == 0:
            status = OrderStatus.FILLED
            self.finished[order_id] = status
        elif order_type is OrderType.MARKET:
            status = OrderStatus.EXPIRED
            self.finished[order_id] = status
        else:
            assert price_cents is not None
            self.resting.append(_Resting(order_id, side, price_cents, remaining, self.seq))
            status = OrderStatus.PARTIALLY_FILLED if trades else OrderStatus.NEW
        return status, trades

    def cancel(self, order_id: int) -> int:
        """Cancel a resting order and return its unfilled quantity."""
        for i, r in enumerate(self.resting):
            if r.order_id == order_id:
                del self.resting[i]
                self.finished[order_id] = OrderStatus.CANCELLED
                return r.remaining
        status = self.finished.get(order_id)
        raise CancelError(order_id, status.value if status else "unknown")

    def resting_state(self) -> list[tuple[str, int, int, int]]:
        """Canonical ``(side, price, order_id, remaining)`` list in priority order."""
        bids = sorted((r for r in self.resting if r.side is Side.BUY), key=lambda r: (-r.price_cents, r.seq))
        asks = sorted((r for r in self.resting if r.side is Side.SELL), key=lambda r: (r.price_cents, r.seq))
        return [(r.side.value, r.price_cents, r.order_id, r.remaining) for r in bids + asks]
