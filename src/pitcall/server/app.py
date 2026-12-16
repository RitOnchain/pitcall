"""The local server behind the cockpit: one page, one WebSocket, one upload.

It listens on this computer only and takes orders, so it is strict about who
may talk to it:

- Host check. Requests must be addressed to 127.0.0.1, localhost or ::1 on
  the server's own port. A web page that points another name at this
  computer (DNS rebinding) is refused.
- Session token. A random token is made at start-up and written into the
  page. The WebSocket and the speech upload require it. Another web page
  cannot read it, because browsers do not let one site read another's pages.
- Origin check. A WebSocket opened by any other web page is refused, even
  though browsers would allow the connection.
- The page loads nothing from the network: its script and styles are
  served from here, and the content security policy forbids anything else.

Routes:
    GET  /            the cockpit
    GET  /static/...  its script, styles and icon
    WS   /ws?token=   events out, speech and typing in
    POST /api/stt     a WAV clip in, its text out (when speech-to-text is set)
    GET  /api/health  {"ok": true}
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import secrets
from importlib import resources
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from .. import __version__
from ..audio.stt import Transcriber, clip_seconds
from ..desk import Desk
from ..market.base import FeedError
from ..secrets import scrub

MAX_AUDIO_BYTES = 4 * 1024 * 1024
MAX_MESSAGE_CHARS = 2000
MIME = {
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".txt": "text/plain; charset=utf-8",
}
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]")


def _web(name: str) -> bytes:
    return resources.files("pitcall").joinpath("web", name).read_bytes()


def allowed_hosts(port: int) -> set[str]:
    return {f"{h}:{port}" for h in LOOPBACK_HOSTS} | ({*LOOPBACK_HOSTS} if port == 80 else set())


class Cockpit:
    """The server's state: the desk, who is connected, and the tick loop."""

    def __init__(
        self,
        desk: Desk,
        *,
        port: int = 8787,
        token: str | None = None,
        stt: Transcriber | None = None,
        note: str = "",
        tick_seconds: float = 1.0,
    ):
        self.desk = desk
        self.port = port
        self.token = token or secrets.token_urlsafe(24)
        self.stt = stt
        self.note = note
        self.tick_seconds = tick_seconds
        self.clients: set[WebSocket] = set()
        self.lock = asyncio.Lock()  # the desk handles one thing at a time
        self._chart_key: tuple[str, int] | None = None

    # ---- checks ----
    def host_ok(self, host: str | None) -> bool:
        return (host or "").lower() in allowed_hosts(self.port)

    def origin_ok(self, origin: str | None) -> bool:
        if not origin:
            return False
        for scheme in ("http://", "https://"):
            if origin.startswith(scheme):
                return origin[len(scheme) :].lower() in allowed_hosts(self.port)
        return False

    def token_ok(self, value: str | None) -> bool:
        return bool(value) and hmac.compare_digest(value.encode(), self.token.encode())

    # ---- sending ----
    async def broadcast(self, events: list[dict[str, Any]]) -> None:
        if not events:
            return
        dead = []
        for ws in list(self.clients):
            try:
                for ev in events:
                    await ws.send_text(json.dumps(ev, default=str))
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    async def chart_event(self) -> dict[str, Any] | None:
        try:
            data = await self.desk.chart()
        except FeedError as exc:
            return {"type": "error", "text": f"Price feed: {exc}"}
        self._chart_key = (data["symbol"], data["bars"][-1][0] if data["bars"] else 0)
        return {"type": "chartdata", **data}

    async def hello(self) -> list[dict[str, Any]]:
        async with self.lock:
            events: list[dict[str, Any]] = [
                {
                    "type": "hello",
                    "version": __version__,
                    "note": self.note,
                    "stt": getattr(self.stt, "name", "") if self.stt else "",
                    "state": await self.desk.snapshot(),
                }
            ]
            chart = await self.chart_event()
            if chart:
                events.append(chart)
        return events

    async def say(self, text: str, source: str) -> None:
        """Run what was said and send every event to every screen as it happens."""
        async with self.lock:
            try:
                async for ev in self.desk.stream(text, source):
                    await self.broadcast([ev])
            except Exception as exc:  # never let one bad turn take the server down
                await self.broadcast([{"type": "error", "text": f"Something went wrong: {scrub(exc, 200)}"}])
            chart = await self.chart_event()
            await self.broadcast([chart] if chart else [])

    async def tick_once(self) -> None:
        async with self.lock:
            try:
                events = await self.desk.tick()
            except Exception as exc:
                events = [{"type": "error", "text": f"Tick failed: {scrub(exc, 200)}"}]
            # A new bar closed, a level changed or the coin changed: send the chart again.
            moved = any(e["type"] in ("fill", "chart") for e in events)
            if self.clients and not moved:
                with contextlib.suppress(FeedError):
                    bars = await self.desk.feed.bars(self.desk.chart_symbol, self.desk.timeframe, 1)
                    moved = (self.desk.chart_symbol, bars[-1].t if bars else 0) != self._chart_key
            if moved and self.clients:
                chart = await self.chart_event()
                if chart:
                    events.append(chart)
        await self.broadcast(events)

    async def tick_forever(self) -> None:
        while True:
            await asyncio.sleep(self.tick_seconds)
            await self.tick_once()


SECURITY_HEADERS = {
    "content-security-policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; media-src 'self' blob:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "cache-control": "no-store",
}


def create_app(cockpit: Cockpit) -> Starlette:
    def guard(request: Request) -> Response | None:
        if not cockpit.host_ok(request.headers.get("host")):
            return PlainTextResponse("Pitcall only answers on this computer.", status_code=403)
        return None

    async def index(request: Request) -> Response:
        if (bad := guard(request)) is not None:
            return bad
        page = _web("index.html").decode("utf-8").replace("{{TOKEN}}", cockpit.token)
        return Response(page, media_type="text/html; charset=utf-8", headers=SECURITY_HEADERS)

    async def static(request: Request) -> Response:
        if (bad := guard(request)) is not None:
            return bad
        name = request.path_params["path"]
        suffix = "." + name.rsplit(".", 1)[-1] if "." in name else ""
        # Flat names only: no folders, no path tricks.
        if suffix not in MIME or "/" in name or "\\" in name or name.startswith("."):
            return PlainTextResponse("Not found", status_code=404)
        try:
            data = _web(name)
        except (FileNotFoundError, IsADirectoryError, OSError):
            return PlainTextResponse("Not found", status_code=404)
        return Response(
            data, media_type=MIME[suffix], headers={"x-content-type-options": "nosniff", "cache-control": "no-store"}
        )

    async def health(request: Request) -> Response:
        if (bad := guard(request)) is not None:
            return bad
        return JSONResponse({"ok": True, "version": __version__})

    async def stt_upload(request: Request) -> Response:
        if (bad := guard(request)) is not None:
            return bad
        if not cockpit.token_ok(request.headers.get("x-pitcall-token")):
            return JSONResponse({"error": "Open the cockpit from the address Pitcall printed."}, status_code=403)
        if cockpit.stt is None:
            return JSONResponse({"error": "Speech-to-text is not set up. Start Pitcall with --stt."}, status_code=409)
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_AUDIO_BYTES:
                return JSONResponse({"error": "That clip is too long."}, status_code=413)
        try:
            clip_seconds(body)
        except ValueError as exc:
            return JSONResponse({"error": f"Could not read the audio: {exc}"}, status_code=400)
        try:
            text = await cockpit.stt.transcribe(body)
        except Exception as exc:
            return JSONResponse({"error": f"Speech-to-text failed: {scrub(exc, 200)}"}, status_code=502)
        return JSONResponse({"text": text})

    async def socket(ws: WebSocket) -> None:
        if (
            not cockpit.host_ok(ws.headers.get("host"))
            or not cockpit.origin_ok(ws.headers.get("origin"))
            or not cockpit.token_ok(ws.query_params.get("token"))
        ):
            await ws.close(code=4403)
            return
        await ws.accept()
        try:
            for ev in await cockpit.hello():
                await ws.send_text(json.dumps(ev, default=str))
            cockpit.clients.add(ws)
            while True:
                raw = await ws.receive_text()
                if len(raw) > MAX_MESSAGE_CHARS:
                    continue
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if msg.get("type") == "say" and isinstance(msg.get("text"), str):
                    source = msg.get("source") if msg.get("source") in ("voice", "text", "button") else "text"
                    await cockpit.say(msg["text"], source)
        except WebSocketDisconnect:
            pass
        finally:
            cockpit.clients.discard(ws)

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):
        task = asyncio.create_task(cockpit.tick_forever()) if cockpit.tick_seconds > 0 else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    app = Starlette(
        routes=[
            Route("/", index),
            Route("/api/health", health),
            Route("/api/stt", stt_upload, methods=["POST"]),
            Route("/static/{path:path}", static),
            WebSocketRoute("/ws", socket),
        ],
        lifespan=lifespan,
    )
    app.state.cockpit = cockpit
    return app
