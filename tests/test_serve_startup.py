"""Serve must fail closed when proxy discovery cannot start."""

import asyncio

from proxybroker.api import Broker
from proxybroker.resolver import Resolver


def test_serve_stops_listening_when_discovery_startup_fails(monkeypatch):
    async def no_egress(self):
        raise RuntimeError("no external IP available")

    monkeypatch.setattr(Resolver, "get_real_ext_ips", no_egress)

    loop = asyncio.new_event_loop()
    broker = Broker(providers=[], loop=loop, stop_broker_on_sigint=False)
    try:
        broker.serve(
            host="127.0.0.1",
            port=0,
            limit=1,
            types=["HTTP"],
            data="127.0.0.1:8080",
        )
        broker._loop.run_until_complete(asyncio.sleep(0.6))

        assert broker._server is None
    finally:
        broker.stop()


def test_serve_keeps_listening_when_discovery_has_no_error(monkeypatch):
    async def fake_egress(self):
        return ["1.2.3.4"]

    async def no_judges(self):
        return None

    monkeypatch.setattr(Resolver, "get_real_ext_ips", fake_egress)
    monkeypatch.setattr("proxybroker.checker.Checker.check_judges", no_judges)

    loop = asyncio.new_event_loop()
    broker = Broker(providers=[], loop=loop, stop_broker_on_sigint=False)
    try:
        broker.serve(host="127.0.0.1", port=0, limit=1, types=["HTTP"])
        broker._loop.run_until_complete(asyncio.sleep(0.05))

        assert broker._server is not None
    finally:
        broker.stop()
