"""FastAPI application: lifespan wiring, error handlers, health check and SPA serving.

Run with ONE worker only: the order book lives in this process's memory.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.routes import router, ws_router
from app.config import Settings, get_settings
from app.engine import CancelError, InvalidOrderError
from app.logging_setup import setup_logging
from app.services.exchange_service import ExchangeService, NotOwnerError
from app.services.rate_limit import RateLimiter
from app.services.simulator import Simulator
from app.services.trade_writer import TradeWriter
from app.services.ws_manager import WSManager

log = logging.getLogger("app.main")

SIM_WAIT_FOR_DB_S = 10


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the application. Tests pass their own ``Settings``."""
    settings = settings or get_settings()
    setup_logging(settings.log_level, settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        writer = TradeWriter(settings)
        ws = WSManager(settings.ws_client_queue_max, settings.ws_max_clients, settings.ws_send_timeout_s)
        service = ExchangeService(settings, writer, ws)
        simulator = Simulator(settings, service)
        app.state.settings = settings
        app.state.writer = writer
        app.state.service = service
        app.state.simulator = simulator
        app.state.rate_limiter = (
            RateLimiter(settings.rate_limit_per_sec, settings.rate_limit_burst) if settings.rate_limit_enabled else None
        )
        service.start()

        async def init_db() -> None:
            """Connect (with retry) in the background so /health answers immediately."""
            if await writer.connect_with_retry():
                trades, max_id = await writer.load_history(50)
                service.load_history(trades, max_id)
                log.info("loaded trade history", extra={"trades": len(trades), "max_order_id": max_id})
            writer.start()

        async def autostart_sim(db_task: asyncio.Task[None]) -> None:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(db_task), timeout=SIM_WAIT_FOR_DB_S)
            simulator.start()

        db_task = asyncio.create_task(init_db(), name="db-init")
        sim_task = asyncio.create_task(autostart_sim(db_task), name="sim-autostart") if settings.sim_autostart else None
        log.info("mini stock exchange started", extra={
            "symbol": settings.symbol,
            "db_mode": writer.mode,
            "static_dir": str(settings.resolved_static_dir()),
        })
        try:
            yield
        finally:
            log.info("shutting down")
            for t in (sim_task, db_task):
                if t is not None and not t.done():
                    t.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await t
            await simulator.stop()
            await service.stop()
            await ws.close_all()
            await writer.stop(flush_timeout_s=10)
            log.info("shutdown complete")

    app = FastAPI(
        title="Mini Stock Exchange",
        version="1.0.0",
        description="Educational single-symbol matching engine. Simulation only: no real money or market data.",
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
    )

    # ------------------------------------------------------------ errors
    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = []
        for e in exc.errors():
            loc = [str(p) for p in e.get("loc", ()) if p not in ("body", "query", "path")]
            msg = str(e.get("msg", "invalid value")).removeprefix("Value error, ")
            details.append({"field": ".".join(loc) or "body", "message": msg, "type": e.get("type")})
        summary = "; ".join(f"{d['field']}: {d['message']}" for d in details) or "invalid request"
        return JSONResponse(status_code=422, content=jsonable_encoder(
            {"error": "validation_error", "message": summary, "details": details}))

    @app.exception_handler(CancelError)
    async def _cancel(_: Request, exc: CancelError) -> JSONResponse:
        code = 404 if exc.reason == "unknown" else 409
        return JSONResponse(status_code=code, content={"error": f"order_{exc.reason}", "message": str(exc)})

    @app.exception_handler(NotOwnerError)
    async def _owner(_: Request, exc: NotOwnerError) -> JSONResponse:
        return JSONResponse(status_code=403, content={"error": "not_owner", "message": str(exc)})

    @app.exception_handler(InvalidOrderError)
    async def _invalid(_: Request, exc: InvalidOrderError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"error": "invalid_order", "message": str(exc)})

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        names = {404: "not_found", 405: "method_not_allowed", 429: "rate_limited", 403: "forbidden"}
        return JSONResponse(status_code=exc.status_code, headers=getattr(exc, "headers", None),
                            content={"error": names.get(exc.status_code, "http_error"), "message": str(exc.detail)})

    # ------------------------------------------------------------ routes (before the SPA catch-all)
    @app.get("/health", include_in_schema=False)
    async def health() -> dict[str, str]:
        """Liveness: answers instantly and never touches the database."""
        return {"status": "ok"}

    app.include_router(router)
    app.include_router(ws_router)

    # ------------------------------------------------------------ SPA
    static_dir = settings.resolved_static_dir()
    if static_dir is not None:
        assets = static_dir / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=assets), name="assets")
    else:
        log.warning("frontend build not found; API only (run `npm run build` in frontend/)")

    @app.get("/{full_path:path}", include_in_schema=False, response_model=None)
    async def spa(full_path: str) -> FileResponse | JSONResponse:
        """Serve index.html for client-side routes; real files from the dist root."""
        first = full_path.split("/", 1)[0]
        if first in ("api", "ws", "health", "assets"):
            return JSONResponse(status_code=404, content={"error": "not_found", "message": f"/{full_path} not found"})
        if static_dir is None:
            return JSONResponse(status_code=404, content={
                "error": "frontend_not_built",
                "message": "Frontend not built. Run `npm ci && npm run build` in frontend/, or use the API under /api.",
            })
        if full_path:
            candidate = (static_dir / full_path).resolve()
            if candidate.is_file() and _is_within(candidate, static_dir):
                return FileResponse(candidate)
        return FileResponse(static_dir / "index.html", headers={"Cache-Control": "no-cache"})

    return app


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


app = create_app()
