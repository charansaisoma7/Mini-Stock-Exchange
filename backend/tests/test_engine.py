"""Unit tests: one or more tests per matching rule."""

from __future__ import annotations

import pytest

from app.engine import CancelError, InvalidOrderError, OrderBook, OrderStatus, OrderType, Side

B, S = Side.BUY, Side.SELL
L, M = OrderType.LIMIT, OrderType.MARKET


def tuples(result):
    return [t.as_tuple() for t in result.trades]


@pytest.fixture()
def book() -> OrderBook:
    return OrderBook(compact_threshold=4)


# ---------------------------------------------------------------- price priority
def test_buy_matches_lowest_ask_first(book: OrderBook) -> None:
    book.submit(1, S, L, 5, 10_200)
    book.submit(2, S, L, 5, 10_000)
    book.submit(3, S, L, 5, 10_100)
    r = book.submit(4, B, L, 12, 10_200)
    assert tuples(r) == [(4, 2, 10_000, 5), (4, 3, 10_100, 5), (4, 1, 10_200, 2)]
    assert r.status is OrderStatus.FILLED


def test_sell_matches_highest_bid_first(book: OrderBook) -> None:
    book.submit(1, B, L, 5, 9_800)
    book.submit(2, B, L, 5, 10_000)
    book.submit(3, B, L, 5, 9_900)
    r = book.submit(4, S, L, 7, 9_800)
    assert tuples(r) == [(2, 4, 10_000, 5), (3, 4, 9_900, 2)]


def test_limit_does_not_trade_through_its_price(book: OrderBook) -> None:
    book.submit(1, S, L, 5, 10_100)
    r = book.submit(2, B, L, 5, 10_000)
    assert r.trades == ()
    assert r.status is OrderStatus.NEW
    assert book.best_bid() == 10_000 and book.best_ask() == 10_100


# ---------------------------------------------------------------- time priority
def test_time_priority_at_same_price(book: OrderBook) -> None:
    book.submit(1, S, L, 3, 10_000)
    book.submit(2, S, L, 3, 10_000)
    book.submit(3, S, L, 3, 10_000)
    r = book.submit(4, B, L, 7, 10_000)
    assert tuples(r) == [(4, 1, 10_000, 3), (4, 2, 10_000, 3), (4, 3, 10_000, 1)]


def test_partial_fill_keeps_original_time_priority(book: OrderBook) -> None:
    book.submit(1, B, L, 10, 10_000)  # oldest
    book.submit(2, B, L, 10, 10_000)
    book.submit(3, S, L, 4, 10_000)   # partially fills #1
    r = book.submit(4, S, L, 8, 10_000)
    # #1 still has priority over #2 despite being touched
    assert tuples(r) == [(1, 4, 10_000, 6), (2, 4, 10_000, 2)]


# ---------------------------------------------------------------- partial fills
def test_partial_fill_incoming_rests_remainder(book: OrderBook) -> None:
    book.submit(1, S, L, 4, 10_000)
    r = book.submit(2, B, L, 10, 10_050)
    assert tuples(r) == [(2, 1, 10_000, 4)]
    assert r.status is OrderStatus.PARTIALLY_FILLED
    assert r.filled_qty == 4 and r.remaining_qty == 6
    assert book.resting_state() == [("buy", 10_050, 2, 6)]


def test_partial_fill_resting_keeps_remainder(book: OrderBook) -> None:
    book.submit(1, S, L, 10, 10_000)
    r = book.submit(2, B, L, 3, 10_000)
    assert r.status is OrderStatus.FILLED
    assert book.resting_state() == [("sell", 10_000, 1, 7)]
    assert book.status_of(1) is OrderStatus.PARTIALLY_FILLED


# ---------------------------------------------------------------- market orders
def test_market_order_sweeps_and_drops_leftover(book: OrderBook) -> None:
    book.submit(1, S, L, 2, 10_000)
    book.submit(2, S, L, 2, 10_500)
    r = book.submit(3, B, M, 10)
    assert tuples(r) == [(3, 1, 10_000, 2), (3, 2, 10_500, 2)]
    assert r.status is OrderStatus.EXPIRED
    assert r.filled_qty == 4 and r.remaining_qty == 0
    assert book.resting_state() == []  # leftover is NOT stored
    assert book.best_bid() is None


def test_market_order_on_empty_book_expires(book: OrderBook) -> None:
    r = book.submit(1, S, M, 5)
    assert r.trades == () and r.status is OrderStatus.EXPIRED and r.filled_qty == 0
    assert book.open_order_count == 0


def test_market_order_fully_filled(book: OrderBook) -> None:
    book.submit(1, B, L, 5, 9_900)
    r = book.submit(2, S, M, 5)
    assert r.status is OrderStatus.FILLED
    assert tuples(r) == [(1, 2, 9_900, 5)]


def test_market_order_with_price_rejected(book: OrderBook) -> None:
    with pytest.raises(InvalidOrderError):
        book.submit(1, B, M, 5, 10_000)


def test_limit_order_without_price_rejected(book: OrderBook) -> None:
    with pytest.raises(InvalidOrderError):
        book.submit(1, B, L, 5, None)


# ---------------------------------------------------------------- trade price
def test_trade_executes_at_resting_price_for_aggressive_buy(book: OrderBook) -> None:
    book.submit(1, S, L, 5, 10_000)
    r = book.submit(2, B, L, 5, 12_345)
    assert r.trades[0].price_cents == 10_000


def test_trade_executes_at_resting_price_for_aggressive_sell(book: OrderBook) -> None:
    book.submit(1, B, L, 5, 10_000)
    r = book.submit(2, S, L, 5, 1)
    assert r.trades[0].price_cents == 10_000
    assert r.trades[0].maker_order_id == 1 and r.trades[0].taker_order_id == 2


# ---------------------------------------------------------------- cancel
def test_cancel_resting_order(book: OrderBook) -> None:
    book.submit(1, B, L, 5, 10_000)
    cancelled = book.cancel(1)
    assert cancelled.remaining == 5
    assert book.resting_state() == []
    assert book.depth(B) == []
    assert book.status_of(1) is OrderStatus.CANCELLED


def test_cancel_partially_filled_order_returns_remainder(book: OrderBook) -> None:
    book.submit(1, B, L, 10, 10_000)
    book.submit(2, S, L, 4, 10_000)
    assert book.cancel(1).remaining == 6


def test_cancel_filled_order_errors(book: OrderBook) -> None:
    book.submit(1, B, L, 5, 10_000)
    book.submit(2, S, L, 5, 10_000)
    with pytest.raises(CancelError) as e:
        book.cancel(1)
    assert e.value.reason == "filled"
    with pytest.raises(CancelError) as e:
        book.cancel(2)
    assert e.value.reason == "filled"


def test_cancel_unknown_order_errors(book: OrderBook) -> None:
    with pytest.raises(CancelError) as e:
        book.cancel(999)
    assert e.value.reason == "unknown"
    assert "unknown" in str(e.value)


def test_double_cancel_errors(book: OrderBook) -> None:
    book.submit(1, S, L, 5, 10_000)
    book.cancel(1)
    with pytest.raises(CancelError) as e:
        book.cancel(1)
    assert e.value.reason == "cancelled"


def test_cancel_market_order_errors(book: OrderBook) -> None:
    book.submit(1, S, M, 5)
    with pytest.raises(CancelError) as e:
        book.cancel(1)
    assert e.value.reason == "expired"


# ---------------------------------------------------------------- lazy deletion
def test_cancelled_order_is_skipped_lazily_when_on_top(book: OrderBook) -> None:
    book.submit(1, S, L, 5, 9_000)   # best ask
    book.submit(2, S, L, 5, 9_500)
    book.cancel(1)
    # The cancelled entry is still physically in the heap ...
    assert book.heap_sizes == (0, 2)
    # ... but never trades, and is discarded when it reaches the top.
    r = book.submit(3, B, L, 5, 10_000)
    assert tuples(r) == [(3, 2, 9_500, 5)]
    assert book.heap_sizes == (0, 0)


def test_best_price_ignores_cancelled_top(book: OrderBook) -> None:
    book.submit(1, B, L, 5, 10_000)
    book.submit(2, B, L, 5, 9_000)
    book.cancel(1)
    assert book.best_bid() == 9_000
    assert [lvl.price_cents for lvl in book.depth(B)] == [9_000]


def test_cancel_middle_of_same_price_queue(book: OrderBook) -> None:
    for oid in (1, 2, 3):
        book.submit(oid, S, L, 2, 10_000)
    book.cancel(2)
    r = book.submit(4, B, L, 4, 10_000)
    assert tuples(r) == [(4, 1, 10_000, 2), (4, 3, 10_000, 2)]


def test_heap_compaction_bounds_memory(book: OrderBook) -> None:
    for oid in range(1, 101):
        book.submit(oid, B, L, 1, 5_000 + oid)
    for oid in range(1, 100):
        book.cancel(oid)
    bids, _ = book.heap_sizes
    assert bids < 100  # compacted at least once
    assert book.compactions >= 1
    assert book.resting_state() == [("buy", 5_100, 100, 1)]


def test_cancelled_id_cannot_be_reused(book: OrderBook) -> None:
    book.submit(1, B, L, 1, 100)
    book.cancel(1)
    with pytest.raises(InvalidOrderError):
        book.submit(1, B, L, 1, 100)


# ---------------------------------------------------------------- depth / aggregates
def test_depth_aggregates_levels(book: OrderBook) -> None:
    book.submit(1, B, L, 5, 10_000)
    book.submit(2, B, L, 7, 10_000)
    book.submit(3, B, L, 1, 9_999)
    book.submit(4, S, L, 2, 10_001)
    bids = book.depth(B, 10)
    asks = book.depth(S, 10)
    assert [(l.price_cents, l.qty, l.orders) for l in bids] == [(10_000, 12, 2), (9_999, 1, 1)]
    assert [(l.price_cents, l.qty, l.orders) for l in asks] == [(10_001, 2, 1)]
    book.submit(5, S, L, 6, 10_000)
    assert [(l.price_cents, l.qty) for l in book.depth(B)] == [(10_000, 6), (9_999, 1)]


def test_depth_limit(book: OrderBook) -> None:
    for i in range(20):
        book.submit(i + 1, S, L, 1, 10_000 + i)
    assert [l.price_cents for l in book.depth(S, 3)] == [10_000, 10_001, 10_002]


def test_fully_filled_orders_removed_from_index(book: OrderBook) -> None:
    book.submit(1, S, L, 5, 10_000)
    book.submit(2, B, L, 5, 10_000)
    assert book.get_order(1) is None and book.get_order(2) is None
    assert book.open_order_count == 0


def test_self_trade_is_allowed(book: OrderBook) -> None:
    book.submit(1, S, L, 5, 10_000, client_id="alice")
    r = book.submit(2, B, L, 5, 10_000, client_id="alice")
    assert tuples(r) == [(2, 1, 10_000, 5)]


def test_client_id_carried(book: OrderBook) -> None:
    book.submit(1, S, L, 5, 10_000, client_id="bob")
    assert book.get_order(1).client_id == "bob"  # type: ignore[union-attr]


def test_readme_worked_example(book: OrderBook) -> None:
    """The exact scenario shown in README.md and docs/matching-example.svg."""
    book.submit(1, S, L, 3, 10_010)  # 09:00:01
    book.submit(3, S, L, 5, 10_020)  # 09:00:02
    book.submit(2, S, L, 2, 10_010)  # 09:00:04
    r = book.submit(9, B, L, 8, 10_020)
    assert tuples(r) == [(9, 1, 10_010, 3), (9, 2, 10_010, 2), (9, 3, 10_020, 3)]
    assert r.status is OrderStatus.FILLED
    assert sum(t.price_cents * t.qty for t in r.trades) == 80_110  # avg $100.1375
    assert book.resting_state() == [("sell", 10_020, 3, 2)]
