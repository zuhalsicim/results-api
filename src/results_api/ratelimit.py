# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Zuhal Karadavut

"""Per-client token bucket, kept in memory.

Each client gets a bucket of BURST tokens that refills at REFILL_PER_SECOND; a
request takes one token or is answered 429 with Retry-After. The buckets live in
this process only, so with several replicas each one limits on its own.
Addresses are held only as dictionary keys and are never logged.
"""

import ipaddress
import math
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from results_api.observability import Metrics
from results_api.problems import problem_response

BURST = 60  # a reader of the site needs a few requests per page; a script gets 60 at most
REFILL_PER_SECOND = 1.0  # 60 requests a minute for as long as a client keeps going
MAX_CLIENTS = 10_000  # about 4 MB (measured); the longest-idle client is dropped first
IPV6_PREFIX = 64  # one IPv6 host usually owns a whole /64, so it is one client
EXEMPT_PATHS = frozenset({"/healthz"})  # health probes must never be throttled


@dataclass(slots=True)
class Bucket:
    tokens: float
    updated: float


class TokenBucket:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.buckets: OrderedDict[str, Bucket] = OrderedDict()

    def take(self, client: str) -> float:
        """Take one token; return 0 if allowed, else the seconds until a token is back."""
        now = self.clock()
        bucket = self.buckets.pop(client, None)
        if bucket is None:
            bucket = Bucket(tokens=BURST, updated=now)
        bucket.tokens = min(BURST, bucket.tokens + (now - bucket.updated) * REFILL_PER_SECOND)
        bucket.updated = now
        self.buckets[client] = bucket
        if len(self.buckets) > MAX_CLIENTS:
            self.buckets.popitem(last=False)
        if bucket.tokens >= 1:
            bucket.tokens -= 1
            return 0.0
        return (1 - bucket.tokens) / REFILL_PER_SECOND


def _strip_port(raw: str) -> str:
    """Strip an optional :port from IPv4 ('1.2.3.4:8080') or bracketed IPv6 ('[::1]:8080')."""
    if raw.startswith("["):
        end = raw.find("]")
        if end != -1 and (end + 1 == len(raw) or raw[end + 1 :].startswith(":")):
            return raw[1:end]
        return raw
    if raw.count(":") == 1:
        host, port = raw.rsplit(":", 1)
        if port.isdigit():
            return host
    return raw


def client_key(scope: Scope, trusted_proxy_hops: int) -> str:
    """The client's address, or its /64 network for IPv6.

    An IPv4-mapped IPv6 address is the same client as the IPv4 address inside it.
    Keying that form by the IPv6 /64 would put every such client in ``::/64``.

    Behind proxies, each one appends the address it saw to X-Forwarded-For, so the
    entry trusted_proxy_hops from the right was written by the outermost trusted proxy.
    Entries further left come from the client and could be anything. A proxy may add
    its entry as a header line of its own, so all lines are read, in order (RFC 9110 5.3).
    """
    address = scope["client"][0] if scope.get("client") else ""
    if trusted_proxy_hops:
        header = ",".join(Headers(scope=scope).getlist("x-forwarded-for"))
        forwarded = [part.strip() for part in header.split(",") if part.strip()]
        if len(forwarded) >= trusted_proxy_hops:
            address = forwarded[-trusted_proxy_hops]
    try:
        parsed = ipaddress.ip_address(_strip_port(address))
    except ValueError:
        return "unparsable"
    if isinstance(parsed, ipaddress.IPv6Address):
        mapped = parsed.ipv4_mapped
        if mapped is not None:
            return str(mapped)
        return str(ipaddress.ip_network(f"{parsed}/{IPV6_PREFIX}", strict=False))
    return str(parsed)


class RateLimitMiddleware:
    def __init__(self, app: ASGIApp, limiter: TokenBucket, metrics: Metrics, trusted_proxy_hops: int) -> None:
        self.app = app
        self.limiter = limiter
        self.metrics = metrics
        self.trusted_proxy_hops = trusted_proxy_hops

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] not in EXEMPT_PATHS:
            wait = self.limiter.take(client_key(scope, self.trusted_proxy_hops))
            if wait:
                self.metrics.rate_limited.inc()
                response = problem_response(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    f"At most {BURST} requests at once and {REFILL_PER_SECOND:g} per second after that.",
                    {"retry-after": str(math.ceil(wait))},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
