"""JSON-RPC 2.0 client for the AICut remote-control endpoint inside Shotcut.

Shotcut writes ``%LOCALAPPDATA%\\Meltytech\\Shotcut\\aicut-remote.json`` with the
port and a per-launch token when it starts; this client reads it automatically.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import os
from pathlib import Path
from typing import Any

import websockets


class ShotcutError(RuntimeError):
    """Raised when the editor returns a JSON-RPC error."""

    def __init__(self, code: int, message: str, method: str = ""):
        super().__init__(f"{method}: {message} (code {code})" if method else message)
        self.code = code
        self.message = message
        self.method = method


def default_connection_file() -> Path:
    override = os.environ.get("AICUT_REMOTE_FILE")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Meltytech" / "Shotcut" / "aicut-remote.json"


def load_connection_info(path: Path | None = None) -> dict[str, Any]:
    path = path or default_connection_file()
    if not path.exists():
        raise ShotcutError(
            -1,
            f"{path} not found - is AICut/Shotcut running (scripts\\run-shotcut.ps1)?",
        )
    return json.loads(path.read_text(encoding="utf-8"))


class ShotcutClient:
    """Async client. Use ``async with ShotcutClient() as sc: await sc.call(...)``."""

    def __init__(self, url: str | None = None, token: str | None = None, timeout: float = 120.0):
        self._url = url
        self._token = token
        self._timeout = timeout
        self._ws: websockets.ClientConnection | None = None
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self._reader: asyncio.Task | None = None
        self.events: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=1000)

    async def connect(self) -> "ShotcutClient":
        if self._url is None or self._token is None:
            info = load_connection_info()
            self._url = self._url or info["url"]
            self._token = self._token or info["token"]
        self._ws = await websockets.connect(
            f"{self._url}?token={self._token}",
            max_size=64 * 1024 * 1024,
            open_timeout=10,
        )
        self._reader = asyncio.create_task(self._read_loop())
        return self

    async def close(self) -> None:
        if self._reader:
            self._reader.cancel()
        if self._ws:
            await self._ws.close()
        self._ws = None

    async def __aenter__(self) -> "ShotcutClient":
        return await self.connect()

    async def __aexit__(self, *exc) -> None:
        await self.close()

    @property
    def connected(self) -> bool:
        return self._ws is not None and self._reader is not None and not self._reader.done()

    async def _read_loop(self) -> None:
        assert self._ws is not None
        try:
            async for raw in self._ws:
                msg = json.loads(raw)
                for item in msg if isinstance(msg, list) else [msg]:
                    fut = self._pending.pop(item.get("id"), None) if "id" in item else None
                    if fut is not None and not fut.done():
                        fut.set_result(item)
                    elif "method" in item and "id" not in item:
                        if self.events.full():
                            self.events.get_nowait()
                        self.events.put_nowait(item)
        except websockets.ConnectionClosed:
            pass
        finally:
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ShotcutError(-1, "connection to Shotcut closed"))
                    fut.exception()  # mark retrieved; a waiting call() still raises it
            self._pending.clear()

    async def call(self, method: str, params: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        """Call a remote method. Keyword args are merged into ``params``."""
        if not self.connected:
            await self.connect()
        assert self._ws is not None
        params = {**(params or {}), **kwargs}
        req_id = next(self._ids)
        fut = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut
        await self._ws.send(
            json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        )
        try:
            reply = await asyncio.wait_for(fut, self._timeout)
        finally:
            self._pending.pop(req_id, None)
        if "error" in reply:
            err = reply["error"]
            raise ShotcutError(err.get("code", -1), err.get("message", "unknown error"), method)
        return reply.get("result")
