import { useEffect, useRef, useState } from "react";

const MAX_TRADES = 300;
const PING_EVERY_MS = 20_000;
const STALE_AFTER_MS = 50_000; // no message (incl. server ping) for this long => reconnect
const BACKOFF_MIN_MS = 1_000;
const BACKOFF_MAX_MS = 30_000;

/** Build the socket URL from the page origin: never hard-coded. */
function socketUrl() {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}/ws`;
}

/**
 * Live exchange state over one WebSocket with keepalive and exponential-backoff reconnect.
 * status: "connecting" | "open" | "reconnecting"
 */
export function useExchangeSocket() {
  const [status, setStatus] = useState("connecting");
  const [book, setBook] = useState(null);
  const [trades, setTrades] = useState([]);
  const [stats, setStats] = useState(null);
  const [everConnected, setEverConnected] = useState(false);
  const [updateTick, setUpdateTick] = useState(0);
  const lastSeq = useRef(0);

  useEffect(() => {
    let ws = null;
    let attempt = 0;
    let stopped = false;
    let reconnectTimer = null;
    let pingTimer = null;
    let staleTimer = null;

    const resetStale = () => {
      clearTimeout(staleTimer);
      staleTimer = setTimeout(() => ws && ws.close(4000, "stale"), STALE_AFTER_MS);
    };

    const refetchTrades = async () => {
      try {
        const r = await fetch("/api/trades?limit=200");
        if (r.ok) {
          const list = await r.json();
          lastSeq.current = list.length ? list[list.length - 1].seq : lastSeq.current;
          setTrades(list.slice(-MAX_TRADES));
        }
      } catch {
        /* next update will retry */
      }
    };

    const connect = () => {
      if (stopped) return;
      setStatus(attempt === 0 ? "connecting" : "reconnecting");
      try {
        ws = new WebSocket(socketUrl());
      } catch {
        scheduleReconnect();
        return;
      }
      ws.onopen = () => {
        attempt = 0;
        setStatus("open");
        setEverConnected(true);
        resetStale();
        clearInterval(pingTimer);
        pingTimer = setInterval(() => {
          if (ws && ws.readyState === WebSocket.OPEN) ws.send('{"type":"ping"}');
        }, PING_EVERY_MS);
      };
      ws.onmessage = (ev) => {
        resetStale();
        let msg;
        try {
          msg = JSON.parse(ev.data);
        } catch {
          return;
        }
        if (msg.type === "snapshot") {
          setBook(msg.book);
          setStats(msg.stats);
          setTrades(msg.trades.slice(-MAX_TRADES));
          lastSeq.current = msg.trades.length ? msg.trades[msg.trades.length - 1].seq : 0;
          setUpdateTick((t) => t + 1);
        } else if (msg.type === "update") {
          setBook(msg.book);
          setStats(msg.stats);
          if (msg.trades.length) {
            const fresh = msg.trades.filter((t) => t.seq > lastSeq.current);
            if (fresh.length) {
              lastSeq.current = fresh[fresh.length - 1].seq;
              setTrades((prev) => {
                const next = prev.concat(fresh);
                return next.length > MAX_TRADES ? next.slice(-MAX_TRADES) : next;
              });
            }
          }
          if (msg.trades_truncated) refetchTrades();
          setUpdateTick((t) => t + 1);
        }
        // "ping"/"pong" only refresh the stale timer
      };
      ws.onclose = () => {
        clearInterval(pingTimer);
        clearTimeout(staleTimer);
        ws = null;
        scheduleReconnect();
      };
      ws.onerror = () => {
        /* onclose follows */
      };
    };

    const scheduleReconnect = () => {
      if (stopped) return;
      attempt += 1;
      setStatus("reconnecting");
      const base = Math.min(BACKOFF_MAX_MS, BACKOFF_MIN_MS * 2 ** Math.min(attempt - 1, 5));
      const delay = base / 2 + Math.random() * (base / 2); // jitter
      clearTimeout(reconnectTimer);
      reconnectTimer = setTimeout(connect, delay);
    };

    // Reconnect immediately when the tab becomes visible or the network returns.
    const kick = () => {
      if (!ws && !stopped) {
        clearTimeout(reconnectTimer);
        attempt = 0;
        connect();
      }
    };
    window.addEventListener("online", kick);
    document.addEventListener("visibilitychange", () => document.visibilityState === "visible" && kick());

    connect();
    return () => {
      stopped = true;
      window.removeEventListener("online", kick);
      clearTimeout(reconnectTimer);
      clearInterval(pingTimer);
      clearTimeout(staleTimer);
      if (ws) ws.close(1000, "unmount");
    };
  }, []);

  return { status, book, trades, stats, everConnected, updateTick };
}
