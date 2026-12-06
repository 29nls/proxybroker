"""Resolver must bind aiodns to the loop that will run its callbacks."""

import asyncio

import aiodns
import pytest

from proxybroker.api import Broker
from proxybroker.resolver import Resolver


def test_resolver_without_loop_defers_dns_resolver(monkeypatch):
    created = []

    def factory(**kwargs):
        created.append(kwargs)
        return object()

    monkeypatch.setattr(aiodns, "DNSResolver", factory)

    Resolver()
    assert created == []


@pytest.mark.asyncio
async def test_resolver_binds_dns_to_current_loop(monkeypatch):
    loop = asyncio.get_running_loop()
    created = []

    def factory(**kwargs):
        created.append(kwargs)
        return object()

    monkeypatch.setattr(aiodns, "DNSResolver", factory)

    Resolver(loop=loop)
    assert created == [{"loop": loop}]


@pytest.mark.asyncio
async def test_broker_done_closes_dns_resolver():
    closed = []

    class FakeResolver:
        async def close(self):
            closed.append(True)

    broker = Broker(asyncio.Queue(), stop_broker_on_sigint=False)
    broker._resolver = FakeResolver()

    broker._done()
    await asyncio.sleep(0)

    assert closed == [True]
