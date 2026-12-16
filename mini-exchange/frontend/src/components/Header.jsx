import { useEffect, useRef, useState } from "react";
import { formatCents, formatCount } from "../lib/money.js";

const STATUS_TEXT = { open: "Live", connecting: "Connecting", reconnecting: "Reconnecting" };
const STATUS_COLOR = { open: "green", connecting: "amber", reconnecting: "red" };

function useDirection(value) {
  const prev = useRef(value);
  const [dir, setDir] = useState("flat");
  useEffect(() => {
    if (value != null && prev.current != null && value !== prev.current) setDir(value > prev.current ? "up" : "down");
    prev.current = value;
  }, [value]);
  return dir;
}

export default function Header({ stats, status, onToggleSim, simBusy }) {
  const last = stats?.last_price_cents ?? null;
  const dir = useDirection(last);
  return (
    <header className="topbar">
      <div className="brand">
        <svg viewBox="0 0 32 32" width="28" height="28" aria-hidden="true">
          <rect x="3" y="16" width="5" height="12" rx="1.5" fill="#22c55e" />
          <rect x="11" y="9" width="5" height="19" rx="1.5" fill="#5b8cff" />
          <rect x="19" y="4" width="5" height="24" rx="1.5" fill="#ef4444" />
        </svg>
        <div>
          <h1>Mini Stock Exchange</h1>
          <span className="muted">{stats?.symbol ?? "DEMO"} · simulated market</span>
        </div>
      </div>

      <div className={`last-price ${dir}`} aria-live="polite">
        <span className="label">Last</span>
        <span className="value">{last == null ? "—" : `$${formatCents(last)}`}</span>
        <span className="arrow">{dir === "up" ? "▲" : dir === "down" ? "▼" : ""}</span>
      </div>

      <dl className="stats">
        <div><dt>Orders/s</dt><dd>{stats ? stats.orders_per_sec : "—"}</dd></div>
        <div><dt>Trades</dt><dd>{stats ? formatCount(stats.trades_total) : "—"}</dd></div>
        <div><dt>Volume</dt><dd>{stats ? formatCount(stats.volume_total) : "—"}</dd></div>
        <div><dt>Resting</dt><dd>{stats ? formatCount(stats.open_orders) : "—"}</dd></div>
        <div className="hide-sm"><dt>DB</dt><dd className={`db ${stats?.db?.state ?? ""}`}>{stats ? (stats.db.mode === "memory" ? "memory" : stats.db.state) : "—"}</dd></div>
      </dl>

      <div className="controls">
        <button type="button" className={`sim-toggle ${stats?.simulator_running ? "on" : ""}`} onClick={onToggleSim} disabled={!stats || simBusy}>
          <span className="knob" />
          Bots {stats?.simulator_running ? "on" : "off"}
        </button>
        <span className={`conn ${STATUS_COLOR[status]}`} title={`WebSocket: ${STATUS_TEXT[status]}`}>
          <span className="dot" />
          {STATUS_TEXT[status]}
        </span>
      </div>
    </header>
  );
}
