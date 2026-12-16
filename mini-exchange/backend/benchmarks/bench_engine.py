"""Benchmark the pure matching engine (no web, no DB).

    python -m benchmarks.bench_engine [--orders 1000000] [--seed 42]

Two passes over the same pre-generated random order stream:
  1. throughput: no per-order timing, wall clock only
  2. latency: perf_counter_ns around every call -> p50 / p99 / p99.9
Order generation happens before timing starts.
"""

from __future__ import annotations

import argparse
import gc
import platform
import random
import sys
import time

from app.engine import CancelError, OrderBook, OrderType, Side

LIMIT, MARKET, CANCEL = 0, 1, 2


def generate(n: int, seed: int) -> list[tuple[int, int, Side, int, int | None]]:
    """(kind, id, side, qty, price) tuples: 70% limit, 15% market, 15% cancel."""
    rng = random.Random(seed)
    ops: list[tuple[int, int, Side, int, int | None]] = []
    mid = 10_000
    next_id = 1
    for _ in range(n):
        mid = min(max(mid + rng.randint(-2, 2), 9_000), 11_000)
        r = rng.random()
        side = Side.BUY if rng.random() < 0.5 else Side.SELL
        if r < 0.15 and next_id > 1:
            ops.append((CANCEL, rng.randint(max(1, next_id - 2_000), next_id - 1), side, 0, None))
            continue
        oid = next_id
        next_id += 1
        qty = rng.randint(1, 100)
        if r < 0.30:
            ops.append((MARKET, oid, side, qty, None))
        else:
            off = rng.randint(-5, 50)  # mostly passive, some aggressive
            price = mid - off if side is Side.BUY else mid + off
            ops.append((LIMIT, oid, side, qty, price))
    return ops


def run(ops: list[tuple[int, int, Side, int, int | None]], timed: bool) -> tuple[float, int, int, list[int]]:
    book = OrderBook()
    submit, cancel = book.submit, book.cancel
    lim, mkt = OrderType.LIMIT, OrderType.MARKET
    lat: list[int] = []
    trades = 0
    rejected_cancels = 0
    clock = time.perf_counter_ns
    gc.collect()
    t0 = time.perf_counter()
    if timed:
        append = lat.append
        for kind, oid, side, qty, price in ops:
            s = clock()
            if kind == CANCEL:
                try:
                    cancel(oid)
                except CancelError:
                    rejected_cancels += 1
            else:
                trades += len(submit(oid, side, lim if kind == LIMIT else mkt, qty, price).trades)
            append(clock() - s)
    else:
        for kind, oid, side, qty, price in ops:
            if kind == CANCEL:
                try:
                    cancel(oid)
                except CancelError:
                    rejected_cancels += 1
            else:
                trades += len(submit(oid, side, lim if kind == LIMIT else mkt, qty, price).trades)
    elapsed = time.perf_counter() - t0
    return elapsed, trades, rejected_cancels, lat


def pct(sorted_ns: list[int], p: float) -> float:
    return sorted_ns[min(len(sorted_ns) - 1, int(len(sorted_ns) * p))] / 1_000


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--orders", type=int, default=1_000_000)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    ops = generate(args.orders, args.seed)
    counts = {k: sum(1 for o in ops if o[0] == k) for k in (LIMIT, MARKET, CANCEL)}
    elapsed, trades, rej, _ = run(ops, timed=False)
    _, _, _, lat = run(ops, timed=True)
    lat.sort()

    print(f"## Engine benchmark ({len(ops):,} operations, seed {args.seed})\n")
    print(f"- Python {platform.python_version()} ({platform.python_implementation()}), {platform.system()} {platform.release()}, {platform.machine()}")
    print(f"- Processor: {platform.processor() or 'unknown'}")
    print(f"- Mix: {counts[LIMIT]:,} limit, {counts[MARKET]:,} market, {counts[CANCEL]:,} cancel ({rej:,} cancels hit already-finished orders)\n")
    print("| Metric | Value |")
    print("|---|---|")
    print(f"| Throughput (operations/sec) | {len(ops) / elapsed:,.0f} |")
    print(f"| Trades produced | {trades:,} |")
    print(f"| Trades/sec | {trades / elapsed:,.0f} |")
    print(f"| Wall time | {elapsed:.2f} s |")
    print(f"| Latency p50 | {pct(lat, 0.50):.2f} us |")
    print(f"| Latency p99 | {pct(lat, 0.99):.2f} us |")
    print(f"| Latency p99.9 | {pct(lat, 0.999):.2f} us |")
    print(f"| Latency max | {lat[-1] / 1_000:.0f} us |")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
