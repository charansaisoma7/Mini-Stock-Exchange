import { memo, useEffect, useRef } from "react";
import { formatCents } from "../lib/money.js";

const SHOW = 40;

function timeOf(iso) {
  // "2026-12-16T10:11:12.345Z" -> "10:11:12" (local time)
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleTimeString("en-GB", { hour12: false });
}

/** Newest trade on top; rows that arrived since the last render flash. */
function TradeTape({ trades }) {
  const seen = useRef(0);
  const prevMax = seen.current;
  const latest = trades.length ? trades[trades.length - 1].seq : 0;
  useEffect(() => {
    seen.current = latest;
  }, [latest]);

  const rows = trades.slice(-SHOW).reverse();
  return (
    <section className="panel tape" aria-label="Trade tape">
      <header className="panel-head"><h2>Trades</h2><span className="muted">live</span></header>
      <div className="tape-cols"><span>Price</span><span>Size</span><span>Time</span></div>
      <ol className="tape-list">
        {rows.length === 0 && <li className="empty">Waiting for the first trade…</li>}
        {rows.map((t) => (
          <li key={t.seq} className={`tape-row ${t.taker_side} ${prevMax && t.seq > prevMax ? "flash" : ""}`}>
            <span className="price">{formatCents(t.price_cents)}</span>
            <span>{t.qty.toLocaleString("en-US")}</span>
            <span className="muted">{timeOf(t.ts)}</span>
          </li>
        ))}
      </ol>
    </section>
  );
}

export default memo(TradeTape);
