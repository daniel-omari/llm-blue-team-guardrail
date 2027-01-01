"""Rate limiting for the endpoints that can call the hosted LLM.

Every check may cost a judge call, and the public demo runs on a free quota. If
someone burned that quota, the judge would go offline and the guardrail would drop
to heuristics only (or block everything, when fail-closed). So two sliding-window
limits apply to POST /classify, /rag/ask and /mcp:

- **per client**, so one visitor can't crowd everyone else out, and
- **global**, a ceiling across all clients that protects the quota even from an
  attacker who rotates IP addresses.

A screen_documents call to the MCP server is judged once per document, so it counts
as that many requests.

The client is identified by IP. Behind a reverse proxy (Hugging Face, nginx) every
request comes from the proxy, so ``TRUSTED_PROXY_HOPS`` says how many proxies in
front of the app append to X-Forwarded-For; the client address is read that many
entries from the right, which a client cannot forge. With 0 (the default) the
header is ignored.

State is in memory, which is right for a single instance; several instances would
need a shared store such as Redis.
"""

from __future__ import annotations

import json
import math
import time
from collections import deque

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import settings

LIMITED_PATHS = ("/classify", "/rag/ask", "/mcp")
WINDOW_SECONDS = 60.0
MAX_TRACKED_CLIENTS = 10_000     # bounds memory if many addresses show up
MAX_MCP_BODY = 2 * 1024 * 1024   # room for 20 documents of 8,000 characters, even escaped


class SlidingWindow:
    """Allow at most ``limit`` events per key in any ``window``-second span."""

    def __init__(self, window: float = WINDOW_SECONDS) -> None:
        self.window = window
        self.events: dict[str, deque[float]] = {}

    def hit(self, key: str, limit: int, now: float, cost: int = 1) -> float:
        """Record ``cost`` events; return 0 if allowed, else the seconds until they would
        be. Anything that costs more than the limit needs an empty window."""
        cost = min(cost, limit)
        q = self.events.setdefault(key, deque())
        while q and q[0] <= now - self.window:
            q.popleft()
        if len(q) + cost > limit:
            return q[len(q) + cost - limit - 1] + self.window - now
        q.extend([now] * cost)
        if len(self.events) > MAX_TRACKED_CLIENTS:
            self._prune(now)
        return 0.0

    def _prune(self, now: float) -> None:
        stale = [k for k, q in self.events.items() if not q or q[-1] <= now - self.window]
        for k in stale:
            del self.events[k]
        while len(self.events) > MAX_TRACKED_CLIENTS:      # still full: drop the oldest
            del self.events[next(iter(self.events))]

    def reset(self) -> None:
        self.events.clear()


limiter = SlidingWindow()
# Kept apart from the clients, so a flood of addresses can't push it out of memory.
global_limiter = SlidingWindow()


def client_ip(request: Request) -> str:
    """The client's address, read through ``trusted_proxy_hops`` proxies."""
    hops = settings.trusted_proxy_hops
    if hops > 0:
        forwarded = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",")]
        forwarded = [p for p in forwarded if p]
        if len(forwarded) >= hops:
            return forwarded[-hops]
    return request.client.host if request.client else "unknown"


def mcp_cost(body: bytes) -> int:
    """How many texts an MCP request asks the guardrail to judge (at least 1)."""
    try:
        data = json.loads(body)
    except ValueError:      # not JSON: the MCP server will refuse it
        return 1
    cost = 0
    for call in data if isinstance(data, list) else [data]:
        params = call.get("params") if isinstance(call, dict) else None
        arguments = params.get("arguments") if isinstance(params, dict) else None
        documents = arguments.get("documents") if isinstance(arguments, dict) else None
        cost += max(1, len(documents)) if isinstance(documents, list) else 1
    return max(1, cost)


async def read_body(receive: Receive, limit: int) -> bytes | None:
    """The whole request body, or None if it is larger than ``limit``."""
    body = b""
    while True:
        message = await receive()
        if message["type"] != "http.request":       # the client hung up
            return body
        body += message.get("body", b"")
        if len(body) > limit:
            return None
        if not message.get("more_body"):
            return body


def replay(body: bytes, receive: Receive) -> Receive:
    """A ``receive`` that hands over the body that was already read, then carries on."""
    sent = False

    async def replayed() -> Message:
        nonlocal sent
        if sent:
            return await receive()
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    return replayed


class RateLimitMiddleware:
    """ASGI middleware applying the per-client and global limits."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST" or not any(
            scope["path"] == p or scope["path"].startswith(p + "/") for p in LIMITED_PATHS
        ):
            await self.app(scope, receive, send)
            return

        cost = 1
        if scope["path"].startswith("/mcp"):
            body = await read_body(receive, MAX_MCP_BODY)
            if body is None:
                too_large = JSONResponse({"detail": "Request body too large."}, status_code=413)
                await too_large(scope, receive, send)
                return
            cost = mcp_cost(body)
            receive = replay(body, receive)

        now = time.monotonic()
        wait = 0.0
        per_client, overall = settings.rate_limit_per_minute, settings.rate_limit_global_per_minute
        if per_client > 0:
            wait = limiter.hit("client:" + client_ip(Request(scope)), per_client, now, cost)
        if not wait and overall > 0:
            wait = global_limiter.hit("all", overall, now, cost)
        if wait:
            retry = max(1, math.ceil(wait))
            response = JSONResponse(
                {"detail": f"Too many requests. Try again in {retry} seconds."},
                status_code=429, headers={"Retry-After": str(retry)},
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)
