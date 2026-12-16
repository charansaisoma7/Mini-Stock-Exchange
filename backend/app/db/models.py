"""SQLAlchemy ORM models. Money is BIGINT cents, quantities INTEGER: no floats."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Index, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Declarative base for all tables."""


class TradeRow(Base):
    """One executed trade."""

    __tablename__ = "trades"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    buy_order_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sell_order_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    price_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    qty: Mapped[int] = mapped_column(Integer, nullable=False)
    taker_side: Mapped[str] = mapped_column(String(4), nullable=False, default="buy")
    executed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (Index("ix_trades_executed_at", "executed_at"),)
