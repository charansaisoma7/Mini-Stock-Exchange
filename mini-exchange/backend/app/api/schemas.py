"""Pydantic v2 request/response models. Strict integers: floats are rejected."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

MAX_QTY = 10_000
MAX_PRICE_CENTS = 10_000_000
RESERVED_CLIENT_IDS = {"sim-bot"}

Qty = Annotated[StrictInt, Field(ge=1, le=MAX_QTY, description="Positive integer quantity, 1..10000")]
PriceCents = Annotated[StrictInt, Field(ge=1, le=MAX_PRICE_CENTS, description="Integer price in cents, 1..10000000")]
ClientId = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]


class OrderIn(BaseModel):
    """POST /api/orders body."""

    model_config = ConfigDict(extra="forbid", json_schema_extra={
        "examples": [
            {"side": "buy", "type": "limit", "qty": 10, "price_cents": 10025, "client_id": "alice"},
            {"side": "sell", "type": "market", "qty": 5, "client_id": "bob"},
        ]
    })

    side: Literal["buy", "sell"]
    type: Literal["limit", "market"]
    qty: Qty
    price_cents: PriceCents | None = None
    client_id: ClientId

    @field_validator("client_id")
    @classmethod
    def _not_reserved(cls, v: str) -> str:
        if v in RESERVED_CLIENT_IDS:
            raise ValueError(f"client_id '{v}' is reserved")
        return v

    @model_validator(mode="after")
    def _price_matches_type(self) -> "OrderIn":
        if self.type == "limit" and self.price_cents is None:
            raise ValueError("price_cents is required for limit orders")
        if self.type == "market" and self.price_cents is not None:
            raise ValueError("price_cents must not be sent for market orders")
        return self


class TradeOut(BaseModel):
    """One trade as returned by the API and WebSocket."""

    seq: int
    buy_order_id: int
    sell_order_id: int
    price_cents: int
    qty: int
    taker_side: Literal["buy", "sell"]
    ts: str


class OrderOut(BaseModel):
    """Result of POST /api/orders."""

    order_id: int
    status: Literal["new", "partially_filled", "filled", "expired"]
    side: Literal["buy", "sell"]
    type: Literal["limit", "market"]
    qty: int
    price_cents: int | None
    filled_qty: int
    remaining_qty: int
    trades: list[TradeOut]
    created_at: str


class CancelOut(BaseModel):
    """Result of DELETE /api/orders/{id}."""

    order_id: int
    status: Literal["cancelled"]
    filled_qty: int
    cancelled_qty: int


class OpenOrderOut(BaseModel):
    """A resting order in GET /api/orders."""

    order_id: int
    side: Literal["buy", "sell"]
    type: Literal["limit", "market"]
    price_cents: int | None
    qty: int
    filled_qty: int
    remaining_qty: int
    status: str
    created_at: str | None


class LevelOut(BaseModel):
    """One aggregated price level."""

    price_cents: int
    qty: int
    orders: int


class BookOut(BaseModel):
    """GET /api/book."""

    symbol: str
    bids: list[LevelOut]
    asks: list[LevelOut]
    best_bid_cents: int | None
    best_ask_cents: int | None
    spread_cents: int | None
    mid_cents: int | None


class ErrorOut(BaseModel):
    """Error envelope used for every 4xx/5xx response."""

    error: str
    message: str
    details: list[dict[str, object]] | None = None
