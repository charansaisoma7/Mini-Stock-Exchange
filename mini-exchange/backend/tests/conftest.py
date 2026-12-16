"""Shared fixtures: an app instance with its lifespan running, plus HTTP clients."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def make_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = dict(
        database_url=None,
        sim_autostart=False,
        rate_limit_enabled=False,
        log_json=False,
        log_level="WARNING",
        static_dir=os.devnull,  # no SPA unless a test asks for one
        ws_max_broadcasts_per_sec=50,
    )
    base.update(overrides)
    return Settings(**base)


@pytest_asyncio.fixture()
async def app() -> AsyncIterator[FastAPI]:
    application = create_app(make_settings())
    async with application.router.lifespan_context(application):
        yield application


@pytest_asyncio.fixture()
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture()
def sync_client() -> Iterator[TestClient]:
    application = create_app(make_settings())
    with TestClient(application) as c:
        yield c


@pytest.fixture()
def spa_dir(tmp_path: Path) -> Path:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>Mini Stock Exchange</title><div id=root></div>")
    (tmp_path / "assets" / "app.js").write_text("console.log('hi')")
    (tmp_path / "favicon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    return tmp_path
