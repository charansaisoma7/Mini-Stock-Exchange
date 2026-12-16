"""Regression tests for the four classic matching-engine mistakes.

1. Using floats for prices.
2. Ignoring time priority at the same price.
3. Trading at the incoming order's price instead of the resting price.
4. Storing the unfilled remainder of a market order in the book.
"""

from __future__ import annotations

import pytest

from app.engine import InvalidOrderError, OrderBook, OrderType, Side
from app.reference.slow_engine import SlowEngine

B, S = Side.BUY, Side.SELL
L, M = OrderType.LIMIT, OrderType.MARKET


# 1. floats ---------------------------------------------------------------------
@pytest.mark.parametrize("bad_price", [100.0, 10.10, 1e4, True, "100", None])
def test_float_or_non_int_price_rejected(bad_price: object) -> None:
    book = OrderBook()
    with pytest.raises(InvalidOrderError):
        book.submit(1, B, L, 1, bad_price)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_qty", [1.0, 0.5, 0, -3, True, "5"])
def test_float_or_non_positive_qty_rejected(bad_qty: object) -> None:
    book = OrderBook()
    with pytest.raises(InvalidOrderError):
        book.submit(1, B, L, bad_qty, 100)  # type: ignore[arg-type]


def test_reference_engine_also_rejects_float_price() -> None:
    with pytest.raises(InvalidOrderError):
        SlowEngine().submit(1, B, L, 1, 10.5)  # type: ignore[arg-type]


def test_cent_arithmetic_is_exact() -> None:
    """0.1 + 0.2 != 0.3 in floats; in integer cents 10 + 20 == 30 always."""
    book = OrderBook()
    book.submit(1, S, L, 1, 10)
    book.submit(2, S, L, 1, 20)
    r = book.submit(3, B, M, 2)
    assert sum(t.price_cents * t.qty for t in r.trades) == 30
    assert all(type(t.price_cents) is int for t in r.trades)
    # Very large but valid prices stay exact too.
    book.submit(4, S, L, 3, 9_999_999)
    r = book.submit(5, B, L, 3, 9_999_999)
    assert r.trades[0].price_cents * r.trades[0].qty == 29_999_997


# 2. time priority -------------------------------------------------------------------
def test_regression_time_priority_not_ignored() -> None:
    book = OrderBook()
    book.submit(10, S, L, 1, 5_000)
    book.submit(5, S, L, 1, 5_000)  # smaller id but arrived LATER
    r = book.submit(20, B, L, 1, 5_000)
    assert r.trades[0].sell_order_id == 10, "oldest arrival must fill first, not lowest id"


def test_regression_time_priority_survives_better_price_arrivals() -> None:
    book = OrderBook()
    book.submit(1, B, L, 1, 100)
    book.submit(2, B, L, 1, 101)
    book.submit(3, B, L, 1, 100)
    r = book.submit(4, S, L, 3, 100)
    assert [t.buy_order_id for t in r.trades] == [2, 1, 3]


# 3. trade price ----------------------------------------------------------------------
def test_regression_trade_at_resting_not_incoming_price() -> None:
    book = OrderBook()
    book.submit(1, S, L, 5, 10_000)
    book.submit(2, S, L, 5, 10_100)
    r = book.submit(3, B, L, 10, 99_999)
    assert [t.price_cents for t in r.trades] == [10_000, 10_100]
    assert 99_999 not in [t.price_cents for t in r.trades]


# 4. market leftovers ------------------------------------------------------------
def test_regression_market_leftover_not_stored() -> None:
    book = OrderBook()
    book.submit(1, B, L, 3, 10_000)
    r = book.submit(2, S, M, 10)
    assert r.filled_qty == 3
    assert book.open_order_count == 0
    assert book.best_ask() is None and book.depth(S) == []
    # A later buy must not find any phantom sell liquidity.
    r2 = book.submit(3, B, M, 10)
    assert r2.trades == ()
