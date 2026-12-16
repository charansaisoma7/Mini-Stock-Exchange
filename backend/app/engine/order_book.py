"""Price-time priority limit order book for a single symbol.

Design
------
* Two binary heaps (``heapq``). Each entry is ``(price_key, seq, order)``:
  bids use ``price_key = -price`` so the highest bid pops first, asks use
  ``price_key = price`` so the lowest ask pops first. ``seq`` is a strictly
  increasing arrival counter, so at equal prices the oldest order wins and
  the ``order`` object itself is never compared.
* Cancellation is lazy: the order is flagged inactive and removed from the
  order index and the level aggregates in O(1). Its heap entry is discarded
  only when it reaches the top. The heap is never scanned on cancel. To keep
  memory bounded, when dead entries on one side outnumber live ones (and
  exceed ``compact_threshold``) that heap is rebuilt once in O(n), which is
  O(1) amortised per cancel.
* Trades always execute at the price of the resting order.
* Market orders never rest: an unfilled remainder is dropped.
* Prices and quantities are plain ``int``; floats are rejected.

This module is pure Python: no web, database or asyncio imports.
"""

from __future__ import annotations

import heapq
from collections import OrderedDict
from typing import Iterator

from .models import (
    CancelError,
    InvalidOrderError,
    Order,
    OrderStatus,
    OrderType,
    PriceLevel,
    Side,
    SubmitResult,
    Trade,
    require_int,
)

HeapEntry = tuple[int, int, Order]


class OrderBook:
    """A single-symbol limit order book with a matching engine.

    Not thread-safe: callers must serialise access (the web layer uses an
    ``asyncio.Lock``).
    """

    def __init__(self, terminal_memory: int = 100_000, compact_threshold: int = 1024) -> None:
        """Create an empty book.

        Args:
            terminal_memory: how many finished (filled/cancelled/expired) order
                ids to remember so that cancelling them gives a precise error.
                Older ones are forgotten and reported as ``unknown``.
            compact_threshold: minimum number of dead heap entries on one side
                before a rebuild is considered.
        """
        self._bids: list[HeapEntry] = []
        self._asks: list[HeapEntry] = []
        self._index: dict[int, Order] = {}
        self._levels: dict[Side, dict[int, list[int]]] = {Side.BUY: {}, Side.SELL: {}}
        self._dead: dict[Side, int] = {Side.BUY: 0, Side.SELL: 0}
        self._terminal: OrderedDict[int, OrderStatus] = OrderedDict()
        self._terminal_memory = terminal_memory
        self._compact_threshold = compact_threshold
        self._seq = 0
        self.trade_count = 0
        self.compactions = 0

    # ------------------------------------------------------------------ submit
    def submit(
        self,
        order_id: int,
        side: Side,
        order_type: OrderType,
        qty: int,
        price_cents: int | None = None,
        client_id: str = "",
    ) -> SubmitResult:
        """Match an incoming order against the book and rest any limit remainder.

        Args:
            order_id: unique, caller-assigned id.
            side: ``Side.BUY`` or ``Side.SELL``.
            order_type: ``OrderType.LIMIT`` or ``OrderType.MARKET``.
            qty: positive integer quantity.
            price_cents: integer limit price in cents; required for limit
                orders and forbidden for market orders.
            client_id: opaque owner tag carried along for the caller.

        Returns:
            A :class:`SubmitResult` with the final status and the trades, in
            execution order.

        Raises:
            InvalidOrderError: on any invalid input or a duplicate ``order_id``.
        """
        require_int("order_id", order_id, minimum=1)
        require_int("qty", qty, minimum=1)
        side = Side(side)
        order_type = OrderType(order_type)
        if order_type is OrderType.LIMIT:
            if price_cents is None:
                raise InvalidOrderError("limit orders require price_cents")
            require_int("price_cents", price_cents, minimum=1)
        elif price_cents is not None:
            raise InvalidOrderError("market orders must not have a price")
        if order_id in self._index or order_id in self._terminal:
            raise InvalidOrderError(f"duplicate order_id {order_id}")

        self._seq += 1
        order = Order(
            order_id=order_id,
            side=side,
            order_type=order_type,
            qty=qty,
            price_cents=price_cents,
            seq=self._seq,
            remaining=qty,
            client_id=client_id,
        )
        trades = self._match(order)

        if order.remaining == 0:
            status = OrderStatus.FILLED
            self._remember(order_id, status)
        elif order_type is OrderType.MARKET:
            # A market order has no price, so it can never rest: drop the rest.
            status = OrderStatus.EXPIRED
            order.active = False
            self._remember(order_id, status)
        else:
            self._rest(order)
            status = OrderStatus.PARTIALLY_FILLED if trades else OrderStatus.NEW

        return SubmitResult(
            order_id=order_id,
            status=status,
            filled_qty=order.filled_qty,
            remaining_qty=order.remaining if status in (OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED) else 0,
            trades=tuple(trades),
        )

    def _match(self, incoming: Order) -> list[Trade]:
        """Fill ``incoming`` against the opposite heap while prices cross."""
        is_buy = incoming.side is Side.BUY
        book = self._asks if is_buy else self._bids
        resting_side = incoming.side.opposite
        levels = self._levels[resting_side]
        limit = incoming.price_cents
        trades: list[Trade] = []

        while incoming.remaining > 0 and book:
            resting = book[0][2]
            if not resting.active:
                heapq.heappop(book)  # lazy deletion of a cancelled order
                self._dead[resting_side] -= 1
                continue
            price = resting.price_cents
            assert price is not None  # resting orders are always limit orders
            if limit is not None and (price > limit if is_buy else price < limit):
                break  # best resting price is worse than our limit

            fill = incoming.remaining if incoming.remaining < resting.remaining else resting.remaining
            incoming.remaining -= fill
            resting.remaining -= fill
            level = levels[price]
            level[0] -= fill

            if is_buy:
                trade = Trade(incoming.order_id, resting.order_id, price, fill,
                              resting.order_id, incoming.order_id, Side.BUY)
            else:
                trade = Trade(resting.order_id, incoming.order_id, price, fill,
                              resting.order_id, incoming.order_id, Side.SELL)
            trades.append(trade)
            self.trade_count += 1

            if resting.remaining == 0:
                heapq.heappop(book)
                resting.active = False
                del self._index[resting.order_id]
                level[1] -= 1
                if level[1] == 0:
                    del levels[price]
                self._remember(resting.order_id, OrderStatus.FILLED)
        return trades

    def _rest(self, order: Order) -> None:
        """Add a limit order remainder to its heap, index and level aggregate."""
        price = order.price_cents
        assert price is not None
        if order.side is Side.BUY:
            heapq.heappush(self._bids, (-price, order.seq, order))
        else:
            heapq.heappush(self._asks, (price, order.seq, order))
        self._index[order.order_id] = order
        level = self._levels[order.side].get(price)
        if level is None:
            self._levels[order.side][price] = [order.remaining, 1]
        else:
            level[0] += order.remaining
            level[1] += 1

    def _remember(self, order_id: int, status: OrderStatus) -> None:
        """Record a terminal status in a bounded LRU so cancel errors are precise."""
        self._terminal[order_id] = status
        if len(self._terminal) > self._terminal_memory:
            self._terminal.popitem(last=False)

    # ------------------------------------------------------------------ cancel
    def cancel(self, order_id: int) -> Order:
        """Cancel a resting order.

        The order is flagged inactive and removed from the index and level
        aggregates immediately; its heap entry is skipped lazily later.

        Returns:
            The cancelled order (``remaining`` is what was left unfilled).

        Raises:
            CancelError: if the order is unknown, already filled, already
                cancelled or was a market order.
        """
        order = self._index.pop(order_id, None)
        if order is None:
            status = self._terminal.get(order_id)
            if status is None:
                raise CancelError(order_id, "unknown")
            raise CancelError(order_id, status.value)
        order.active = False
        price = order.price_cents
        assert price is not None
        levels = self._levels[order.side]
        level = levels[price]
        level[0] -= order.remaining
        level[1] -= 1
        if level[1] == 0:
            del levels[price]
        self._dead[order.side] += 1
        self._remember(order_id, OrderStatus.CANCELLED)
        self._maybe_compact(order.side)
        return order

    def _maybe_compact(self, side: Side) -> None:
        """Rebuild one heap without dead entries once they dominate it."""
        dead = self._dead[side]
        heap = self._bids if side is Side.BUY else self._asks
        if dead < self._compact_threshold or dead * 2 < len(heap):
            return
        live = [entry for entry in heap if entry[2].active]
        heapq.heapify(live)
        if side is Side.BUY:
            self._bids = live
        else:
            self._asks = live
        self._dead[side] = 0
        self.compactions += 1

    # ------------------------------------------------------------------ queries
    def _clean_top(self, side: Side) -> Order | None:
        """Pop cancelled entries off the top of one heap and return the best live order."""
        heap = self._bids if side is Side.BUY else self._asks
        while heap:
            order = heap[0][2]
            if order.active:
                return order
            heapq.heappop(heap)
            self._dead[side] -= 1
        return None

    def best_bid(self) -> int | None:
        """Highest resting bid price in cents, or ``None``."""
        order = self._clean_top(Side.BUY)
        return order.price_cents if order else None

    def best_ask(self) -> int | None:
        """Lowest resting ask price in cents, or ``None``."""
        order = self._clean_top(Side.SELL)
        return order.price_cents if order else None

    def depth(self, side: Side, levels: int = 10) -> list[PriceLevel]:
        """Top ``levels`` aggregated price levels, best price first."""
        agg = self._levels[Side(side)]
        pick = heapq.nlargest if side is Side.BUY else heapq.nsmallest
        return [PriceLevel(p, agg[p][0], agg[p][1]) for p in pick(levels, agg)]

    def get_order(self, order_id: int) -> Order | None:
        """Return a live resting order, or ``None``."""
        return self._index.get(order_id)

    def open_orders(self) -> Iterator[Order]:
        """Iterate over all live resting orders (unspecified order)."""
        return iter(self._index.values())

    def status_of(self, order_id: int) -> OrderStatus | None:
        """Status of a live or recently finished order, or ``None`` if unknown."""
        order = self._index.get(order_id)
        if order is not None:
            return OrderStatus.PARTIALLY_FILLED if order.remaining < order.qty else OrderStatus.NEW
        return self._terminal.get(order_id)

    def resting_state(self) -> list[tuple[str, int, int, int]]:
        """Canonical book state ``(side, price, order_id, remaining)`` in priority order.

        Used by tests to compare against the reference engine.
        """
        bids = sorted((o for o in self._index.values() if o.side is Side.BUY),
                      key=lambda o: (-(o.price_cents or 0), o.seq))
        asks = sorted((o for o in self._index.values() if o.side is Side.SELL),
                      key=lambda o: (o.price_cents or 0, o.seq))
        return [(o.side.value, o.price_cents or 0, o.order_id, o.remaining) for o in bids + asks]

    @property
    def open_order_count(self) -> int:
        """Number of live resting orders."""
        return len(self._index)

    @property
    def heap_sizes(self) -> tuple[int, int]:
        """Raw heap lengths ``(bids, asks)`` including dead entries (for tests)."""
        return len(self._bids), len(self._asks)
