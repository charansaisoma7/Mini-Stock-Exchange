"""Synchronous SQLAlchemy engine helpers.

The DB is only touched from worker threads (``asyncio.to_thread``) by the
trade writer and at startup, never from the matching path.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Sequence

from sqlalchemy import Engine, create_engine, func, insert, select, text

from .models import Base, TradeRow

log = logging.getLogger("app.db")


def make_engine(url: str, pool_size: int = 3) -> Engine:
    """Create a small, self-healing connection pool."""
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=pool_size,
        max_overflow=2,
        pool_recycle=300,
        connect_args={"connect_timeout": 5},
    )


def ping(engine: Engine) -> None:
    """Raise if the database is not reachable."""
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))


def create_schema(engine: Engine) -> None:
    """Create tables and indexes if they do not exist."""
    Base.metadata.create_all(engine)


def insert_trades(engine: Engine, rows: Sequence[dict[str, Any]]) -> None:
    """Insert a batch of trades in one transaction."""
    if not rows:
        return
    with engine.begin() as conn:
        conn.execute(insert(TradeRow), list(rows))


def load_recent_trades(engine: Engine, limit: int) -> list[dict[str, Any]]:
    """Most recent ``limit`` trades, oldest first."""
    with engine.connect() as conn:
        rows = conn.execute(
            select(
                TradeRow.buy_order_id,
                TradeRow.sell_order_id,
                TradeRow.price_cents,
                TradeRow.qty,
                TradeRow.taker_side,
                TradeRow.executed_at,
            )
            .order_by(TradeRow.executed_at.desc(), TradeRow.id.desc())
            .limit(limit)
        ).all()
    out = [dict(r._mapping) for r in rows]
    out.reverse()
    return out


def max_order_id(engine: Engine) -> int:
    """Highest order id ever persisted, so ids stay unique across restarts."""
    with engine.connect() as conn:
        a = conn.execute(select(func.max(TradeRow.buy_order_id))).scalar() or 0
        b = conn.execute(select(func.max(TradeRow.sell_order_id))).scalar() or 0
    return int(max(a, b))


def count_trades(engine: Engine) -> int:
    """Total number of persisted trades."""
    with engine.connect() as conn:
        return int(conn.execute(select(func.count()).select_from(TradeRow)).scalar() or 0)


def to_iso(ts: datetime) -> str:
    """ISO-8601 with milliseconds and a Z suffix."""
    return ts.isoformat(timespec="milliseconds").replace("+00:00", "Z")
