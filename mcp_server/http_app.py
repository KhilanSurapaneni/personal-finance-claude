"""The HTTP transport: the MCP tools at ``/mcp`` behind a small guard (CLAUDE.md §7.2).

Checks run in this order, cheapest first, before the MCP server sees anything:

1. path is ``/mcp``              → else 404
2. Host is the tunnel hostname   → else 400 (or localhost, for local testing)
3. body ≤ 64 KB                  → else 413
4. too many failed sign-ins from this client → 429
5. Cloudflare Access JWT valid, email allowed → else 401
6. per-owner rate limit          → 429

Every rejection is a bare status with an empty body: no hint about why. The
server binds to 127.0.0.1 only; Cloudflare Tunnel is the only way in from
outside. Requests are stateless (no MCP session state kept between calls).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from mcp_server.audit import current_caller
from mcp_server.auth import HEADER, AccessVerifier, AuthError

log = logging.getLogger(__name__)

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

MCP_PATH = "/mcp"
MAX_BODY_BYTES = 64 * 1024
FAILED_AUTH_PER_MIN = 10
LOCAL_HOSTS = ("127.0.0.1", "localhost")


class SlidingWindow:
    """At most ``limit`` events per key in any 60-second window."""

    def __init__(self, limit: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.limit = limit
        self._clock = clock
        self._events: dict[str, deque[float]] = defaultdict(deque)

    def _trim(self, key: str) -> deque[float]:
        now, events = self._clock(), self._events[key]
        while events and now - events[0] >= 60:
            events.popleft()
        return events

    def blocked(self, key: str) -> bool:
        """True if ``key`` is at its limit (doesn't record anything)."""
        return len(self._trim(key)) >= self.limit

    def hit(self, key: str) -> bool:
        """Record one event; return False if it went over the limit."""
        events = self._trim(key)
        if len(events) >= self.limit:
            return False
        events.append(self._clock())
        return True


def _headers(scope: Scope) -> dict[str, str]:
    return {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}


async def _reject(send: Send, status: int) -> None:
    await send({"type": "http.response.start", "status": status, "headers": []})
    await send({"type": "http.response.body", "body": b""})


class Guard:
    """ASGI middleware enforcing the checks in the module docstring."""

    def __init__(
        self,
        app: ASGIApp,
        verifier: AccessVerifier,
        *,
        public_host: str,
        rate_per_min: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.app = app
        self.verifier = verifier
        self.public_host = public_host.lower()
        self.owner_limit = SlidingWindow(rate_per_min, clock)
        self.failure_limit = SlidingWindow(FAILED_AUTH_PER_MIN, clock)

    def _host_ok(self, host: str) -> bool:
        name = host.lower().rsplit(":", 1)[0] if not host.startswith("[") else host
        return name == self.public_host or name in LOCAL_HOSTS

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            return  # no websockets
        if scope.get("path", "").rstrip("/") != MCP_PATH:
            await _reject(send, 404)
            return
        headers = _headers(scope)
        if not self._host_ok(headers.get("host", "")):
            await _reject(send, 400)
            return
        try:
            if int(headers.get("content-length", "0")) > MAX_BODY_BYTES:
                await _reject(send, 413)
                return
        except ValueError:
            await _reject(send, 400)
            return
        client = headers.get("cf-connecting-ip") or (scope.get("client") or ("?",))[0]
        if self.failure_limit.blocked(client):
            await _reject(send, 429)
            return
        try:
            email = await asyncio.to_thread(self.verifier.verify, headers.get(HEADER))
        except AuthError as exc:
            self.failure_limit.hit(client)
            log.warning("Rejected /mcp request: %s", exc)
            await _reject(send, 401)
            return
        if not self.owner_limit.hit(email):
            await _reject(send, 429)
            return
        token = current_caller.set(f"http:{email}")  # who the audit log records
        try:
            await self.app(scope, receive, send)
        finally:
            current_caller.reset(token)


def build_http_app(
    server: MCPServer[Any],
    verifier: AccessVerifier,
    *,
    public_host: str,
    rate_per_min: int,
    clock: Callable[[], float] = time.monotonic,
) -> ASGIApp:
    """The MCP server's Streamable HTTP app wrapped in ``Guard``."""
    host = public_host.lower()
    inner = server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        max_request_body_size=MAX_BODY_BYTES,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[host, "127.0.0.1:*", "localhost:*"],
            allowed_origins=[
                f"https://{host}",
                "https://claude.ai",
                "https://claude.com",
                "http://127.0.0.1:*",
                "http://localhost:*",
            ],
        ),
    )
    return Guard(inner, verifier, public_host=host, rate_per_min=rate_per_min, clock=clock)
