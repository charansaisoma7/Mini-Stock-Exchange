import { useEffect, useRef } from "react";
import { AreaSeries, ColorType, createChart } from "lightweight-charts";
import { formatCents } from "../lib/money.js";

/** One point per second: the last trade price in that second (values stay integer cents). */
function toSeries(trades) {
  const out = [];
  for (const t of trades) {
    const time = Math.floor(Date.parse(t.ts) / 1000);
    if (!Number.isFinite(time)) continue;
    if (out.length && out[out.length - 1].time === time) out[out.length - 1].value = t.price_cents;
    else if (!out.length || time > out[out.length - 1].time) out.push({ time, value: t.price_cents });
  }
  return out;
}

export default function PriceChart({ trades }) {
  const host = useRef(null);
  const series = useRef(null);
  const chart = useRef(null);

  useEffect(() => {
    const c = createChart(host.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: "#8b93a7", fontSize: 11 },
      grid: { vertLines: { color: "rgba(255,255,255,0.04)" }, horzLines: { color: "rgba(255,255,255,0.04)" } },
      rightPriceScale: { borderVisible: false },
      timeScale: { borderVisible: false, timeVisible: true, secondsVisible: true },
      crosshair: { horzLine: { labelBackgroundColor: "#2a3142" }, vertLine: { labelBackgroundColor: "#2a3142" } },
      localization: { priceFormatter: (cents) => `$${formatCents(Math.round(cents))}` },
      handleScroll: false,
      handleScale: false,
    });
    series.current = c.addSeries(AreaSeries, {
      lineColor: "#5b8cff",
      topColor: "rgba(91,140,255,0.35)",
      bottomColor: "rgba(91,140,255,0.02)",
      lineWidth: 2,
      priceLineVisible: true,
      priceFormat: { type: "custom", formatter: (cents) => `$${formatCents(Math.round(cents))}`, minMove: 1 },
    });
    chart.current = c;
    return () => {
      c.remove();
      chart.current = null;
      series.current = null;
    };
  }, []);

  useEffect(() => {
    if (!series.current) return;
    const data = toSeries(trades);
    series.current.setData(data);
    if (data.length > 1) chart.current.timeScale().fitContent();
  }, [trades]);

  return (
    <section className="panel chart" aria-label="Price chart">
      <header className="panel-head"><h2>Price</h2><span className="muted">last trades</span></header>
      <div className="chart-host" ref={host}>
        {trades.length === 0 && <div className="chart-empty">Chart appears after the first trades</div>}
      </div>
    </section>
  );
}
