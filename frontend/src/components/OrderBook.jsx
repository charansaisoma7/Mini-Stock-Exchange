import { memo } from "react";
import { formatCents } from "../lib/money.js";

const DEPTH = 10;

function withCumulative(levels) {
  let cum = 0;
  return levels.map((l) => {
    cum += l.qty;
    return { ...l, cum };
  });
}

function Row({ level, side, max, onPick }) {
  const pct = max ? Math.max(2, Math.round((level.cum / max) * 100)) : 0;
  return (
    <button
      type="button"
      className={`book-row ${side}`}
      onClick={() => onPick(level.price_cents)}
      title="Click to use this price"
    >
      <span className="depth-bar" style={{ width: `${pct}%` }} />
      <span className="price">{formatCents(level.price_cents)}</span>
      <span className="qty">{level.qty.toLocaleString("en-US")}</span>
      <span className="cum">{level.cum.toLocaleString("en-US")}</span>
    </button>
  );
}

function SkeletonRows({ n }) {
  return Array.from({ length: n }, (_, i) => <div key={i} className="book-row skeleton" />);
}

/** Asks on top (best ask nearest the spread), bids below, depth bars by cumulative size. */
function OrderBook({ book, onPickPrice }) {
  if (!book) {
    return (
      <section className="panel book">
        <header className="panel-head"><h2>Order book</h2></header>
        <SkeletonRows n={8} />
        <div className="spread-row skeleton" />
        <SkeletonRows n={8} />
      </section>
    );
  }
  const asks = withCumulative(book.asks.slice(0, DEPTH));
  const bids = withCumulative(book.bids.slice(0, DEPTH));
  const max = Math.max(asks.at(-1)?.cum ?? 0, bids.at(-1)?.cum ?? 0);
  const spread = book.spread_cents;
  const exactMid =
    book.best_bid_cents != null && book.best_ask_cents != null
      ? book.best_bid_cents + book.best_ask_cents // twice the mid, kept integer
      : null;
  const midText =
    exactMid == null ? "—" : `${formatCents(Math.trunc(exactMid / 2))}${exactMid % 2 ? "5" : ""}`;

  return (
    <section className="panel book" aria-label="Order book">
      <header className="panel-head">
        <h2>Order book</h2>
        <span className="muted">{book.symbol}</span>
      </header>
      <div className="book-cols"><span>Price</span><span>Size</span><span>Total</span></div>
      <div className="asks">
        {asks.length === 0 && <div className="empty">No asks</div>}
        {[...asks].reverse().map((l) => (
          <Row key={`a${l.price_cents}`} level={l} side="ask" max={max} onPick={onPickPrice} />
        ))}
      </div>
      <div className="spread-row">
        <span>
          Mid <strong>{midText}</strong>
        </span>
        <span className="muted">
          Spread {spread == null ? "—" : formatCents(spread)}
          {spread != null && exactMid ? ` (${((spread * 20000) / exactMid).toFixed(1)} bps)` : ""}
        </span>
      </div>
      <div className="bids">
        {bids.map((l) => (
          <Row key={`b${l.price_cents}`} level={l} side="bid" max={max} onPick={onPickPrice} />
        ))}
        {bids.length === 0 && <div className="empty">No bids</div>}
      </div>
    </section>
  );
}

export default memo(OrderBook);
