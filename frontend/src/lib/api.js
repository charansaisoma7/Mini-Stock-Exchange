// Thin REST client. Relative URLs only: the same origin serves the API and the SPA.

const CLIENT_KEY = "mini-stock-exchange.client_id";

/** A stable per-browser id, kept in localStorage, used to find "my" orders. */
export function getClientId() {
  try {
    let id = localStorage.getItem(CLIENT_KEY);
    if (!id || !/^[A-Za-z0-9_-]{1,64}$/.test(id)) {
      const rand = Array.from(crypto.getRandomValues(new Uint8Array(8)), (b) => b.toString(36).padStart(2, "0")).join("");
      id = `web-${rand}`.slice(0, 64);
      localStorage.setItem(CLIENT_KEY, id);
    }
    return id;
  } catch {
    return "web-anonymous";
  }
}

async function request(method, url, body) {
  let res;
  try {
    res = await fetch(url, {
      method,
      headers: body ? { "Content-Type": "application/json" } : undefined,
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new Error("Network error: the server may be waking up, try again in a moment");
  }
  let data = null;
  try {
    data = await res.json();
  } catch {
    /* non-JSON error page */
  }
  if (!res.ok) {
    const msg = (data && (data.message || data.detail)) || `Request failed (${res.status})`;
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return data;
}

export const api = {
  placeOrder: (order) => request("POST", "/api/orders", order),
  cancelOrder: (id, clientId) => request("DELETE", `/api/orders/${id}?client_id=${encodeURIComponent(clientId)}`),
  openOrders: (clientId) => request("GET", `/api/orders?client_id=${encodeURIComponent(clientId)}`),
  simulator: (action) => request("POST", `/api/simulator/${action}`),
};
