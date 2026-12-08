# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Zuhal Karadavut

import pytest
from fastapi.testclient import TestClient

from conftest import FakeClock
from results_api import ratelimit
from results_api.ratelimit import BURST, TokenBucket, client_key


def scope(peer: str | None, *forwarded: str) -> dict[str, object]:
    headers = [(b"x-forwarded-for", line.encode()) for line in forwarded]
    return {"type": "http", "client": (peer, 40000) if peer else None, "headers": headers}


def test_burst_then_refill() -> None:
    clock = FakeClock()
    limiter = TokenBucket(clock)
    assert all(limiter.take("a") == 0 for _ in range(BURST))
    assert limiter.take("a") == pytest.approx(1.0)
    assert limiter.take("b") == 0
    clock.now += 0.5
    assert limiter.take("a") == pytest.approx(0.5)
    clock.now += 1.0
    assert limiter.take("a") == 0


def test_buckets_never_hold_more_than_the_burst() -> None:
    clock = FakeClock()
    limiter = TokenBucket(clock)
    limiter.take("a")
    clock.now += 3600
    assert sum(limiter.take("a") == 0 for _ in range(BURST + 5)) == BURST


def test_memory_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ratelimit, "MAX_CLIENTS", 3)
    limiter = TokenBucket(FakeClock())
    for client in ["a", "b", "c", "d"]:
        limiter.take(client)
    assert list(limiter.buckets) == ["b", "c", "d"]


def test_client_key_without_proxies_uses_the_peer() -> None:
    assert client_key(scope("203.0.113.9", "198.51.100.1"), trusted_proxy_hops=0) == "203.0.113.9"


def test_client_key_takes_the_entry_written_by_the_trusted_proxy() -> None:
    spoofed = scope("10.0.0.2", "1.2.3.4, 198.51.100.7")
    assert client_key(spoofed, trusted_proxy_hops=1) == "198.51.100.7"
    assert client_key(spoofed, trusted_proxy_hops=2) == "1.2.3.4"


def test_client_key_reads_a_proxy_entry_sent_as_its_own_header_line() -> None:
    spoofed = scope("10.0.0.2", "1.2.3.4", "198.51.100.7")
    assert client_key(spoofed, trusted_proxy_hops=1) == "198.51.100.7"


def test_client_key_falls_back_to_the_peer_when_the_header_is_short() -> None:
    assert client_key(scope("10.0.0.2"), trusted_proxy_hops=1) == "10.0.0.2"
    assert client_key(scope("10.0.0.2", "198.51.100.7"), trusted_proxy_hops=2) == "10.0.0.2"


def test_ipv4_mapped_ipv6_shares_the_ipv4_bucket() -> None:
    mapped = client_key(scope("::ffff:192.0.2.1"), trusted_proxy_hops=0)
    native = client_key(scope("192.0.2.1"), trusted_proxy_hops=0)
    assert mapped == native == "192.0.2.1"
    limiter = TokenBucket(FakeClock())
    assert all(limiter.take(mapped) == 0 for _ in range(BURST))
    assert limiter.take(native) > 0
    assert client_key(scope("2001:db8:1:2::1"), trusted_proxy_hops=0) == "2001:db8:1:2::/64"


def test_ipv6_clients_are_grouped_by_their_64_network() -> None:
    first = client_key(scope("2001:db8:1:2::1"), trusted_proxy_hops=0)
    second = client_key(scope("2001:db8:1:2:ffff::9"), trusted_proxy_hops=0)
    assert first == second == "2001:db8:1:2::/64"


def test_client_key_strips_optional_proxy_ports() -> None:
    v4 = scope("10.0.0.2", "198.51.100.7:54321")
    v6 = scope("10.0.0.2", "[2001:db8:1:2::9]:443")
    malformed = scope("10.0.0.2", "[2001:db8::1]junk")
    assert client_key(v4, trusted_proxy_hops=1) == "198.51.100.7"
    assert client_key(v6, trusted_proxy_hops=1) == "2001:db8:1:2::/64"
    assert client_key(malformed, trusted_proxy_hops=1) == "unparsable"


def test_unparsable_addresses_share_one_bucket() -> None:
    assert client_key(scope(None), trusted_proxy_hops=0) == "unparsable"
    assert client_key(scope("10.0.0.2", "not-an-ip"), trusted_proxy_hops=1) == "unparsable"


def test_the_app_answers_429_with_retry_after(client: TestClient, clock: FakeClock) -> None:
    for _ in range(BURST):
        assert client.get("/v1/projects").status_code == 200
    limited = client.get("/v1/sql-under-compression/summary")
    assert limited.status_code == 429
    assert limited.headers["retry-after"] == "1"
    assert limited.headers["content-type"] == "application/problem+json"
    assert client.get("/healthz").status_code == 200
    clock.now += 1
    assert client.get("/v1/projects").status_code == 200
