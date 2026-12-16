"""REST endpoints under /api and the /ws WebSocket."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, WebSocket, WebSocketDisconnect, status

from app.api.schemas import BookOut, CancelOut, ClientId, OpenOrderOut, OrderIn, OrderOut, TradeOut
from app.services.exchange_service import ExchangeService

log = logging.getLogger("app.api")

router = APIRouter(prefix="/api")
ws_router = APIRouter()


def get_service(request: Request) -> ExchangeService:
    """The single ExchangeService instance."""
    return request.app.state.service


def client_ip(request: Request) -> str:
    """Client address (uvicorn --proxy-headers resolves X-Forwarded-For behind Render's proxy)."""
    return request.client.host if request.client else "unknown"


def rate_limited(request: Request) -> None:
    """Dependency: per-IP token bucket on write endpoints."""
    limiter = request.app.state.rate_limiter
    if limiter is not None and not limiter.allow(client_ip(request)):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "rate limit exceeded: slow down a little")


@router.post("/orders", response_model=OrderOut, status_code=201, dependencies=[Depends(rate_limited)],
             summary="Submit a limit or market order")
async def submit_order(body: OrderIn, svc: ExchangeService = Depends(get_service)) -> dict[str, Any]:
    """Match the order immediately; any limit remainder rests in the book."""
    return await svc.submit_order(body.side, body.type, body.qty, body.price_cents, body.client_id)


@router.delete("/orders/{order_id}", response_model=CancelOut, dependencies=[Depends(rate_limited)],
               summary="Cancel a resting order")
async def cancel_order(
    order_id: int = Path(ge=1),
    client_id: ClientId = Query(description="Owner of the order (must match the submitter)"),
    svc: ExchangeService = Depends(get_service),
) -> dict[str, Any]:
    """Cancel an order you own. 404 if unknown, 409 if already filled/cancelled."""
    return await svc.cancel_order(order_id, client_id)


@router.get("/orders", response_model=list[OpenOrderOut], summary="Open orders for one client")
async def open_orders(client_id: ClientId = Query(), svc: ExchangeService = Depends(get_service)) -> list[dict[str, Any]]:
    """Resting orders submitted with this client_id."""
    return svc.open_orders(client_id)


@router.get("/book", response_model=BookOut, summary="Aggregated order book")
async def book(depth: int = Query(10, ge=1, le=50), svc: ExchangeService = Depends(get_service)) -> dict[str, Any]:
    """Top ``depth`` price levels per side."""
    return svc.book_snapshot(depth)


@router.get("/trades", response_model=list[TradeOut], summary="Recent trades")
async def trades(limit: int = Query(50, ge=1, le=200), svc: ExchangeService = Depends(get_service)) -> list[dict[str, Any]]:
    """Most recent trades, oldest first."""
    return svc.recent_trades(limit)


@router.get("/stats", summary="Exchange statistics")
async def stats(svc: ExchangeService = Depends(get_service)) -> dict[str, Any]:
    """Counters, last price, simulator and persistence state."""
    return svc.stats()


@router.post("/simulator/{action}", dependencies=[Depends(rate_limited)], summary="Start or stop the simulator")
async def simulator(action: str, request: Request) -> dict[str, Any]:
    """``action`` is ``start`` or ``stop``."""
    sim = request.app.state.simulator
    if not request.app.state.settings.sim_allow_remote_control:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "simulator control is disabled on this server")
    if action == "start":
        sim.start()
    elif action == "stop":
        await sim.stop()
    else:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "action must be 'start' or 'stop'")
    return {"running": sim.running}


@ws_router.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    """Snapshot on connect, then coalesced updates and periodic pings."""
    svc: ExchangeService = ws.app.state.service
    manager = svc.ws
    if not manager.has_capacity():
        await ws.close(code=1013)  # try again later
        return
    await ws.accept()
    manager.register(ws, svc.snapshot_message())
    try:
        while True:
            raw = await asyncio.wait_for(ws.receive_text(), timeout=svc.settings.ws_ping_interval_s * 4)
            if len(raw) > 1_000:
                break
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("type") == "ping":
                manager.publish_to(ws, json.dumps({"type": "pong"}))
    except (WebSocketDisconnect, asyncio.TimeoutError, RuntimeError):
        pass
    except Exception:  # noqa: BLE001
        log.exception("websocket receive loop failed")
    finally:
        manager.unregister(ws)
