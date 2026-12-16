import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Header from "./components/Header.jsx";
import MyOrders from "./components/MyOrders.jsx";
import OrderBook from "./components/OrderBook.jsx";
import OrderEntry from "./components/OrderEntry.jsx";
import PriceChart from "./components/PriceChart.jsx";
import Toasts from "./components/Toasts.jsx";
import TradeTape from "./components/TradeTape.jsx";
import { useExchangeSocket } from "./hooks/useExchangeSocket.js";
import { api, getClientId } from "./lib/api.js";
import { formatCents } from "./lib/money.js";

const WAKE_HINT_AFTER_MS = 2500;
const MY_ORDERS_REFRESH_MS = 1500;

export default function App() {
  const clientId = useMemo(() => getClientId(), []);
  const { status, book, trades, stats, everConnected, updateTick } = useExchangeSocket();
  const [toasts, setToasts] = useState([]);
  const [picked, setPicked] = useState(null);
  const [myOrders, setMyOrders] = useState([]);
  const [cancelling, setCancelling] = useState(() => new Set());
  const [simBusy, setSimBusy] = useState(false);
  const [showWake, setShowWake] = useState(false);
  const lastRefresh = useRef(0);

  useEffect(() => {
    const t = setTimeout(() => setShowWake(true), WAKE_HINT_AFTER_MS);
    return () => clearTimeout(t);
  }, []);

  const toast = useCallback((kind, title, body) => {
    const id = Math.random().toString(36).slice(2);
    setToasts((ts) => [...ts.slice(-3), { id, kind, title, body }]);
    setTimeout(() => setToasts((ts) => ts.filter((t) => t.id !== id)), kind === "error" ? 6000 : 3500);
  }, []);

  const refreshMine = useCallback(async () => {
    lastRefresh.current = Date.now();
    try {
      setMyOrders(await api.openOrders(clientId));
    } catch {
      /* ignore transient errors */
    }
  }, [clientId]);

  // Keep "my orders" in sync with fills by others, throttled.
  useEffect(() => {
    if (!everConnected) return;
    const wait = Math.max(0, MY_ORDERS_REFRESH_MS - (Date.now() - lastRefresh.current));
    const t = setTimeout(refreshMine, wait);
    return () => clearTimeout(t);
  }, [updateTick, everConnected, refreshMine]);

  const placeOrder = useCallback(
    async (order) => {
      try {
        const res = await api.placeOrder({ ...order, client_id: clientId });
        const filled = res.filled_qty;
        const what = `${order.side === "buy" ? "Buy" : "Sell"} ${order.qty}`;
        if (res.status === "filled") {
          const avg = res.trades.reduce((s, t) => s + t.price_cents * t.qty, 0);
          toast("success", `${what} filled`, `${filled} @ avg $${formatCents(Math.round(avg / filled))}`);
        } else if (res.status === "partially_filled") {
          toast("info", `${what} partially filled`, `${filled} filled, ${res.remaining_qty} resting`);
        } else if (res.status === "expired") {
          toast(filled ? "info" : "error", filled ? `${what}: ${filled} filled` : "Market order not filled",
            filled ? "Unfilled remainder was cancelled (market orders never rest)" : "No liquidity on the other side");
        } else {
          toast("info", `${what} resting`, `Order #${res.order_id} is in the book`);
        }
        refreshMine();
      } catch (e) {
        toast("error", "Order rejected", e.message);
      }
    },
    [clientId, toast, refreshMine],
  );

  const cancel = useCallback(
    async (id) => {
      setCancelling((s) => new Set(s).add(id));
      try {
        const res = await api.cancelOrder(id, clientId);
        toast("info", `Order #${id} cancelled`, `${res.cancelled_qty} cancelled`);
      } catch (e) {
        toast("error", "Cancel failed", e.message);
      } finally {
        setCancelling((s) => {
          const n = new Set(s);
          n.delete(id);
          return n;
        });
        refreshMine();
      }
    },
    [clientId, toast, refreshMine],
  );

  const toggleSim = useCallback(async () => {
    setSimBusy(true);
    try {
      const res = await api.simulator(stats?.simulator_running ? "stop" : "start");
      toast("info", res.running ? "Bots started" : "Bots paused", res.running ? "Simulated traders are back" : "The book is all yours");
    } catch (e) {
      toast("error", "Could not toggle bots", e.message);
    } finally {
      setSimBusy(false);
    }
  }, [stats, toast]);

  const onPickPrice = useCallback((cents) => setPicked({ cents, at: Date.now() }), []);
  const loading = !everConnected;

  return (
    <div className="app">
      <Header stats={stats} status={status} onToggleSim={toggleSim} simBusy={simBusy} />

      {loading && showWake && (
        <div className="wake" role="status">
          <span className="spinner" aria-hidden="true" />
          <div>
            <strong>Waking up the server…</strong>
            <span>On the free tier this can take up to a minute after a period of inactivity. The page connects automatically.</span>
          </div>
        </div>
      )}
      {!loading && status !== "open" && (
        <div className="wake warn" role="status">
          <span className="spinner" aria-hidden="true" />
          <div><strong>Connection lost, reconnecting…</strong><span>Live data resumes automatically.</span></div>
        </div>
      )}

      <main className="grid">
        <OrderBook book={book} onPickPrice={onPickPrice} />
        <div className="center">
          <PriceChart trades={trades} />
          <OrderEntry
            pickedPrice={picked}
            bestBid={book?.best_bid_cents}
            bestAsk={book?.best_ask_cents}
            onSubmit={placeOrder}
            disabled={loading}
          />
        </div>
        <div className="side">
          <TradeTape trades={trades} />
          <MyOrders orders={myOrders} onCancel={cancel} cancelling={cancelling} clientId={clientId} />
        </div>
      </main>

      <footer className="footer">
        <p>
          <strong>Simulation only.</strong> Educational matching engine with simulated traders. No real money, no real
          securities, no real market data. Nothing here is investment advice.
        </p>
        <p className="muted">
          Price-time priority · integer cents · <a href="/api/docs">API docs</a>
        </p>
      </footer>

      <Toasts toasts={toasts} onDismiss={(id) => setToasts((ts) => ts.filter((t) => t.id !== id))} />
    </div>
  );
}
