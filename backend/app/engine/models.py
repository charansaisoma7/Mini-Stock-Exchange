"""Core value types shared by the matching engine and the reference engine.

Everything here is pure Python with no I/O. Prices are integer cents and
quantities are positive integers: floats are rejected on purpose so that
rounding errors can never creep into matching.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Side(str, Enum):
    """Which side of the book an order belongs to."""

    BUY = "buy"
    SELL = "sell"

    @property
    def opposite(self) -> "Side":
        """Return the other side of the book."""
        return Side.SELL if self is Side.BUY else Side.BUY


class OrderType(str, Enum):
    """Supported order types."""

    LIMIT = "limit"
    MARKET = "market"


class OrderStatus(str, Enum):
    """Lifecycle state of an order after the engine has processed it.

    NEW              resting in the book, nothing filled yet
    PARTIALLY_FILLED resting in the book, some quantity already filled
    FILLED           fully filled, no longer in the book
    CANCELLED        cancelled by the owner, no longer in the book
    EXPIRED          market order whose unfilled remainder was dropped
                     (``filled_qty`` tells how much did trade, possibly 0)
    """

    NEW = "new"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class EngineError(Exception):
    """Base class for errors raised by the engine."""


class InvalidOrderError(EngineError, ValueError):
    """The order violates a basic rule (non-integer price, bad quantity, ...)."""


class CancelError(EngineError):
    """A cancel request could not be honoured.

    ``reason`` is one of ``"unknown"``, ``"filled"``, ``"cancelled"`` or
    ``"expired"`` so callers can map it to a precise error message.
    """

    def __init__(self, order_id: int, reason: str) -> None:
        self.order_id = order_id
        self.reason = reason
        messages = {
            "unknown": f"order {order_id} is unknown",
            "filled": f"order {order_id} is already fully filled",
            "cancelled": f"order {order_id} is already cancelled",
            "expired": f"order {order_id} was a market order and is no longer live",
        }
        super().__init__(messages.get(reason, f"order {order_id} cannot be cancelled ({reason})"))


@dataclass(slots=True, eq=False)
class Order:
    """A single order. Mutable: ``remaining`` and ``active`` change as it fills.

    ``seq`` is the engine-assigned arrival sequence number and defines time
    priority. A partially filled resting order keeps its original ``seq``.
    """

    order_id: int
    side: Side
    order_type: OrderType
    qty: int
    price_cents: int | None
    seq: int
    remaining: int = field(default=0)
    active: bool = field(default=True)
    client_id: str = field(default="")

    @property
    def filled_qty(self) -> int:
        """Quantity filled so far."""
        return self.qty - self.remaining


@dataclass(frozen=True, slots=True)
class Trade:
    """An execution between a resting (maker) order and an incoming (taker) order.

    ``price_cents`` is always the price of the order that was already resting.
    """

    buy_order_id: int
    sell_order_id: int
    price_cents: int
    qty: int
    maker_order_id: int
    taker_order_id: int
    taker_side: Side

    def as_tuple(self) -> tuple[int, int, int, int]:
        """Compact representation used by the differential tests."""
        return (self.buy_order_id, self.sell_order_id, self.price_cents, self.qty)


@dataclass(frozen=True, slots=True)
class SubmitResult:
    """What happened to an incoming order."""

    order_id: int
    status: OrderStatus
    filled_qty: int
    remaining_qty: int
    trades: tuple[Trade, ...]


@dataclass(frozen=True, slots=True)
class PriceLevel:
    """Aggregated quantity at one price on one side of the book."""

    price_cents: int
    qty: int
    orders: int


def require_int(name: str, value: object, minimum: int = 1) -> int:
    """Return ``value`` if it is a real ``int`` (not bool/float) and >= ``minimum``.

    Raises:
        InvalidOrderError: if the value is not an integer or is too small.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidOrderError(
            f"{name} must be an integer (got {type(value).__name__}); prices are integer cents"
        )
    if value < minimum:
        raise InvalidOrderError(f"{name} must be >= {minimum} (got {value})")
    return value
