import { formatCents } from "../lib/money.js";

/** Open orders for this browser's client_id, with cancel buttons. */
export default function MyOrders({ orders, onCancel, cancelling, clientId }) {
  return (
    <section className="panel mine" aria-label="My open orders">
      <header className="panel-head">
        <h2>My open orders</h2>
        <span className="muted mono" title="Stored in this browser (localStorage)">{clientId}</span>
      </header>
      {orders.length === 0 ? (
        <p className="empty">No open orders. Limit orders that do not fill right away show up here.</p>
      ) : (
        <ul className="mine-list">
          {orders.map((o) => (
            <li key={o.order_id} className={`mine-row ${o.side}`}>
              <span className={`pill ${o.side}`}>{o.side}</span>
              <span className="mono">
                {o.remaining_qty.toLocaleString("en-US")}
                {o.filled_qty ? <span className="muted"> / {o.qty.toLocaleString("en-US")}</span> : null}
              </span>
              <span className="mono">@ ${formatCents(o.price_cents)}</span>
              <button
                type="button"
                className="ghost"
                onClick={() => onCancel(o.order_id)}
                disabled={cancelling.has(o.order_id)}
                aria-label={`Cancel order ${o.order_id}`}
              >
                {cancelling.has(o.order_id) ? "…" : "Cancel"}
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
