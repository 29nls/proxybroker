"""Fail-closed judge gating: no silent empty result when a judge is missing."""

import pytest

from proxybroker.api import Broker
from proxybroker.checker import Checker
from proxybroker.judge import Judge
from proxybroker.resolver import Resolver


@pytest.mark.asyncio
async def test_smtp_judge_dns_only_is_not_verified(monkeypatch):
    async def fake_resolve(self, host):
        return "1.2.3.4"

    monkeypatch.setattr(Resolver, "resolve", fake_resolve)

    judge = Judge("smtp://smtp.example.invalid")
    await judge.check(["1.2.3.4"])

    assert judge.is_working is False


@pytest.mark.asyncio
async def test_checker_fails_closed_for_requested_protocol_without_judge(monkeypatch):
    async def fake_check(self, real_ext_ip=None):
        return None

    monkeypatch.setattr(Judge, "check", fake_check)
    checker = Checker(judges=["http://judge.example.invalid"], types={"HTTPS": "Anonymous"})

    with pytest.raises(RuntimeError, match="HTTPS"):
        await checker.check_judges()


@pytest.mark.asyncio
async def test_find_propagates_judge_failure_to_caller(monkeypatch):
    async def fake_check_judges(self):
        raise RuntimeError("Not found judges for: HTTPS")

    async def fake_ips(self):
        return ["1.2.3.4"]

    monkeypatch.setattr(Checker, "check_judges", fake_check_judges)
    monkeypatch.setattr(Resolver, "get_real_ext_ips", fake_ips)

    broker = Broker(providers=[], stop_broker_on_sigint=False)
    with pytest.raises(RuntimeError, match="HTTPS"):
        await broker.find(types=["HTTPS"], data="1.2.3.4:8080", limit=1)
