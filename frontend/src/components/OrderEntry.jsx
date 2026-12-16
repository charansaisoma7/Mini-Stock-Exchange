import { useEffect, useState } from "react";
import { centsToInput, formatCents, parseDollarsToCents } from "../lib/money.js";

const MAX_QTY = 10_000;
const MAX_PRICE_CENTS = 10_000_000;

/** Buy/sell + limit/market ticket. Prices typed in dollars, sent as integer cents. */
export default function OrderEntry({ pickedPrice, bestBid, bestAsk, onSubmit, disabled }) {
  const [side, setSide] = useState("buy");
  const [type, setType] = useState("limit");
  const [qty, setQty] = useState("10");
  const [price, setPrice] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (pickedPrice) setPrice(centsToInput(pickedPrice.cents));
  }, [pickedPrice]);

  // Prefill a sensible price once the book is known.
  useEffect(() => {
    if (price === "" && type === "limit") {
      const ref = side === "buy" ? bestBid : bestAsk;
      if (ref) setPrice(centsToInput(ref));
    }
  }, [bestBid, bestAsk, side, type, price]);

  const qtyNum = /^\d+$/.test(qty.trim()) ? parseInt(qty, 10) : NaN;
  const qtyError = !Number.isInteger(qtyNum) || qtyNum < 1 || qtyNum > MAX_QTY ? `Quantity must be 1–${MAX_QTY.toLocaleString()}` : null;
  const cents = type === "limit" ? parseDollarsToCents(price) : null;
  const priceError =
    type === "limit" && (cents === null || cents < 1 || cents > MAX_PRICE_CENTS)
      ? "Enter a price like 100.25 (max 2 decimals)"
      : null;
  const notional = !qtyError && cents ? cents * qtyNum : null;

  const submit = async (e) => {
    e.preventDefault();
    if (qtyError || priceError || busy) return;
    setBusy(true);
    try {
      await onSubmit({ side, type, qty: qtyNum, ...(type === "limit" ? { price_cents: cents } : {}) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="panel entry" aria-label="Order entry">
      <header className="panel-head"><h2>Place order</h2></header>
      <form onSubmit={submit} noValidate>
        <div className="seg" role="group" aria-label="Side">
          <button type="button" className={side === "buy" ? "on buy" : ""} onClick={() => setSide("buy")}>Buy</button>
          <button type="button" className={side === "sell" ? "on sell" : ""} onClick={() => setSide("sell")}>Sell</button>
        </div>
        <div className="seg small" role="group" aria-label="Order type">
          <button type="button" className={type === "limit" ? "on" : ""} onClick={() => setType("limit")}>Limit</button>
          <button type="button" className={type === "market" ? "on" : ""} onClick={() => setType("market")}>Market</button>
        </div>

        <label className="field">
          <span>Quantity</span>
          <input inputMode="numeric" value={qty} onChange={(e) => setQty(e.target.value)} aria-invalid={!!qtyError} />
        </label>
        {type === "limit" ? (
          <label className="field">
            <span>Limit price ($)</span>
            <input inputMode="decimal" value={price} placeholder="100.00" onChange={(e) => setPrice(e.target.value)} aria-invalid={!!priceError} />
          </label>
        ) : (
          <p className="hint">Market orders fill immediately at the best prices; any unfilled rest is cancelled.</p>
        )}
        {(qtyError || priceError) && <p className="field-error">{qtyError || priceError}</p>}
        <div className="notional">
          <span className="muted">Notional</span>
          <span>{notional != null ? `$${formatCents(notional)}` : type === "market" ? "at market" : "—"}</span>
        </div>
        <button type="submit" className={`submit ${side}`} disabled={disabled || busy || !!qtyError || !!priceError}>
          {busy ? "Sending…" : `${side === "buy" ? "Buy" : "Sell"} ${Number.isInteger(qtyNum) ? qtyNum : ""} DEMO`}
        </button>
      </form>
    </section>
  );
}
