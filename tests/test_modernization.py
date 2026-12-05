"""Regression tests for the modernization pass: behavior we must not lose."""

import asyncio
import heapq

import pytest

from proxybroker.api import Broker
from proxybroker.checker import Checker, _get_anonymity_lvl
from proxybroker.proxy import Proxy
from proxybroker.resolver import Resolver
from proxybroker.server import ProxyPool


class FakeJudge:
    marks = {"via": 0, "proxy": 0}


class FakeProxy:
    def log(self, *args, **kwargs):
        pass


@pytest.fixture
def judge():
    return FakeJudge()


@pytest.fixture
def proxy():
    return FakeProxy()


def test_heap_accepts_equal_priority_proxies():
    """Two proxies with identical priority must not raise TypeError."""
    a = Proxy("1.1.1.1", 80)
    b = Proxy("2.2.2.2", 80)
    heap = []
    heapq.heappush(heap, (1.0, a))
    heapq.heappush(heap, (1.0, b))
    assert len(heap) == 2


def test_anonymity_accepts_ipv6_from_dual_stack(judge, proxy):
    """A dual-stack host must be recognized even when the page shows IPv6."""
    ip = "2402:8780:1075:3a8:eb91:3507:a9b4:e74b"
    content = f"origin: {ip}"
    ips = ["158.140.163.82", ip]
    assert _get_anonymity_lvl(ips, proxy, judge, content) == "Transparent"


def test_anonymity_still_accepts_a_single_ip(judge, proxy):
    """Legacy string input keeps the old semantics."""
    content = "origin: 1.2.3.4"
    assert _get_anonymity_lvl("1.2.3.4", proxy, judge, content) == "Transparent"
    assert _get_anonymity_lvl("9.9.9.9", proxy, judge, content) == "High"


def test_anonymity_keeps_via_marking(judge, proxy):
    judge.marks = {"via": 1, "proxy": 1}
    content = "origin: 1.2.3.4 via 1.2.3.5 via 1.2.3.7 proxy 1.2.3.6 proxy 1.2.3.8"
    assert _get_anonymity_lvl("9.9.9.9", proxy, judge, content) == "Anonymous"


def test_resolver_recognizes_ipv6_literal():
    assert Resolver.host_is_ip("2402:8780:1075::1")
    assert Resolver.host_is_ip("127.0.0.1")
    assert not Resolver.host_is_ip("example.com")


def test_pool_strategy_validation_and_wiring():
    """CLI passes a strategy into the pool; invalid values fail early."""
    assert ProxyPool.STRATEGIES == ("best", "fastest", "random")
    pool = ProxyPool([], strategy="fastest")
    assert pool._strategy == "fastest"
    with pytest.raises(ValueError):
        ProxyPool([], strategy="unknown")


@pytest.mark.asyncio
async def test_data_proxies_wait_for_judges(monkeypatch):
    """A check must not start before the judge pool is verified.

    Regression: proxies loaded from raw data were checked while the judge
    pool was still empty, so every check failed with "No judges".
    """
    events = []

    async def fake_judges(self):
        events.append("judges-start")
        await asyncio.sleep(0.05)
        events.append("judges-done")

    async def fake_check(self, proxy):
        events.append("check")
        return True

    async def fake_ips(self):
        return ["1.2.3.4"]

    monkeypatch.setattr(Checker, "check_judges", fake_judges)
    monkeypatch.setattr(Checker, "check", fake_check)
    monkeypatch.setattr(Resolver, "get_real_ext_ips", fake_ips)

    broker = Broker(providers=[], stop_broker_on_sigint=False)
    await broker.find(types=["HTTPS"], data="1.2.3.4:8080", limit=1)
    for _ in range(100):
        if "check" in events:
            break
        await asyncio.sleep(0.01)

    assert events.index("judges-done") < events.index("check")
