"""Differential test: the fast heap engine must agree with the slow reference engine.

1,000 random sequences x 300 operations each (limit / market / cancel mix,
prices squeezed into a few ticks so collisions are constant). Every trade
tuple, every status, every cancel outcome, and the final book (including
the aggregated depth) must be identical. Seeds are fixed, so any failure
reproduces with ``run_sequence(seed)``.
"""

from __future__ import annotations

import random
from collections import defaultdict

import pytest

from app.engine import CancelError, OrderBook, OrderType, Side
from app.reference.slow_engine import SlowEngine

SEQUENCES = 1_000
OPS_PER_SEQUENCE = 300
CHUNKS = 10


def run_sequence(seed: int) -> int:
    """Replay one random sequence through both engines; return the number of trades."""
    rng = random.Random(seed)
    fast = OrderBook(compact_threshold=rng.choice([1, 4, 1024]), terminal_memory=10_000)
    slow = SlowEngine()
    base = rng.randint(50, 10_000)
    width = rng.choice([1, 2, 3, 5, 10])  # 1 => every order at one or two prices
    submitted: list[int] = []
    next_id = 1
    n_trades = 0

    for step in range(OPS_PER_SEQUENCE):
        roll = rng.random()
        ctx = f"seed={seed} step={step}"
        if roll < 0.25 and submitted:
            # Cancel: mostly real ids, sometimes unknown ones.
            oid = rng.choice(submitted) if rng.random() < 0.9 else next_id + 1000
            fast_out: object
            slow_out: object
            try:
                fast_out = fast.cancel(oid).remaining
            except CancelError as exc:
                fast_out = ("error", exc.reason)
            try:
                slow_out = slow.cancel(oid)
            except CancelError as exc:
                slow_out = ("error", exc.reason)
            assert fast_out == slow_out, f"cancel mismatch {ctx} id={oid}"
            continue

        side = Side.BUY if rng.random() < 0.5 else Side.SELL
        qty = rng.randint(1, 12)
        oid = next_id
        next_id += 1
        submitted.append(oid)
        if roll < 0.45:
            otype, price = OrderType.MARKET, None
        else:
            otype, price = OrderType.LIMIT, base + rng.randint(-width, width)

        res = fast.submit(oid, side, otype, qty, price)
        slow_status, slow_trades = slow.submit(oid, side, otype, qty, price)
        fast_trades = [t.as_tuple() for t in res.trades]
        assert fast_trades == slow_trades, f"trade mismatch {ctx}"
        assert res.status == slow_status, f"status mismatch {ctx}"
        n_trades += len(fast_trades)

        if step % 25 == 0:
            assert fast.resting_state() == slow.resting_state(), f"book mismatch {ctx}"

    final = slow.resting_state()
    assert fast.resting_state() == final, f"final book mismatch seed={seed}"

    # Aggregated depth must match the reference's resting orders exactly.
    agg: dict[str, dict[int, int]] = {"buy": defaultdict(int), "sell": defaultdict(int)}
    for side_name, price, _oid, remaining in final:
        agg[side_name][price] += remaining
    bids = [(lvl.price_cents, lvl.qty) for lvl in fast.depth(Side.BUY, 1_000)]
    asks = [(lvl.price_cents, lvl.qty) for lvl in fast.depth(Side.SELL, 1_000)]
    assert bids == sorted(agg["buy"].items(), key=lambda kv: -kv[0]), f"bid depth seed={seed}"
    assert asks == sorted(agg["sell"].items()), f"ask depth seed={seed}"
    best_bid = bids[0][0] if bids else None
    best_ask = asks[0][0] if asks else None
    assert fast.best_bid() == best_bid and fast.best_ask() == best_ask
    if best_bid is not None and best_ask is not None:
        assert best_bid < best_ask, "book must never be left crossed"
    return n_trades


@pytest.mark.parametrize("chunk", range(CHUNKS))
def test_engine_matches_reference(chunk: int) -> None:
    per_chunk = SEQUENCES // CHUNKS
    total = 0
    for seed in range(chunk * per_chunk, (chunk + 1) * per_chunk):
        total += run_sequence(seed)
    assert total > per_chunk * 10, "sequences should produce plenty of trades"
