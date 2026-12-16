"""WebSocket fan-out that can never block the engine.

Each client gets a bounded queue and its own sender task. Publishing is a
non-blocking ``put_nowait`` per client; a client whose queue is full (too
slow) or whose send fails or times out (dead) is dropped. The engine never
awaits a socket.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from fastapi import WebSocket

log = logging.getLogger("app.ws")


class _Client:
    __slots__ = ("ws", "queue", "task", "closed")

    def __init__(self, ws: WebSocket, maxsize: int) -> None:
        self.ws = ws
        self.queue: asyncio.Queue[str] = asyncio.Queue(maxsize=maxsize)
        self.task: asyncio.Task[None] | None = None
        self.closed = False


class WSManager:
    """Registry of connected clients."""

    def __init__(self, queue_max: int, max_clients: int, send_timeout_s: int) -> None:
        """Configure limits; see Settings.ws_*."""
        self._clients: dict[WebSocket, _Client] = {}
        self._queue_max = queue_max
        self._max_clients = max_clients
        self._send_timeout = send_timeout_s
        self.dropped_slow = 0
        self.messages_sent = 0

    @property
    def count(self) -> int:
        """Number of connected clients."""
        return len(self._clients)

    def has_capacity(self) -> bool:
        """True if another client may connect."""
        return len(self._clients) < self._max_clients

    def register(self, ws: WebSocket, first_message: str) -> None:
        """Register an accepted socket; ``first_message`` (the snapshot) is sent first."""
        client = _Client(ws, self._queue_max)
        client.queue.put_nowait(first_message)
        client.task = asyncio.create_task(self._sender(client), name="ws-sender")
        self._clients[ws] = client

    def publish(self, message: str) -> None:
        """Queue a serialised message for every client without awaiting."""
        for client in list(self._clients.values()):
            try:
                client.queue.put_nowait(message)
            except asyncio.QueueFull:
                self.dropped_slow += 1
                log.info("dropping slow websocket client")
                self._schedule_drop(client)

    def publish_to(self, ws: WebSocket, message: str) -> None:
        """Queue a message for a single client (e.g. a pong)."""
        client = self._clients.get(ws)
        if client is None:
            return
        try:
            client.queue.put_nowait(message)
        except asyncio.QueueFull:
            self.dropped_slow += 1
            self._schedule_drop(client)

    async def _sender(self, client: _Client) -> None:
        try:
            while True:
                msg = await client.queue.get()
                await asyncio.wait_for(client.ws.send_text(msg), timeout=self._send_timeout)
                self.messages_sent += 1
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - any send failure means the client is gone
            self._schedule_drop(client)

    def _schedule_drop(self, client: _Client) -> None:
        if client.closed:
            return
        client.closed = True
        self._clients.pop(client.ws, None)
        asyncio.get_running_loop().create_task(self._close(client))

    async def _close(self, client: _Client) -> None:
        if client.task is not None and client.task is not asyncio.current_task():
            client.task.cancel()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(client.ws.close(code=1011), timeout=2)

    def unregister(self, ws: WebSocket) -> None:
        """Remove a client after its receive loop ended."""
        client = self._clients.pop(ws, None)
        if client is not None:
            client.closed = True
            if client.task is not None:
                client.task.cancel()

    async def close_all(self) -> None:
        """Close every socket (shutdown)."""
        clients = list(self._clients.values())
        self._clients.clear()
        for c in clients:
            c.closed = True
            if c.task is not None:
                c.task.cancel()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(c.ws.close(code=1001), timeout=1)
