"""Characterization tests for the CLI and the loopback `serve` control plane."""

import asyncio

import pytest

from proxybroker.cli import cli
from proxybroker.proxy import Proxy
from proxybroker.server import Server


class _StopLoop(KeyboardInterrupt):
    pass


class _FakeLoop:
    def run_forever(self):
        raise _StopLoop

    def run_until_complete(self, coro):
        coro.close()
        return None

    def stop(self):
        pass


class _FakeAsyncio:
    Queue = asyncio.Queue

    @staticmethod
    def new_event_loop():
        return _FakeLoop()

    @staticmethod
    def set_event_loop(loop):
        pass


class _FakeBroker:
    def __init__(self, queue, **kwargs):
        self.kwargs = kwargs
        self.serve_calls = []
        self.stopped = False

    def serve(self, **kwargs):
        self.serve_calls.append(kwargs)

    def stop(self):
        self.stopped = True


def _patch_cli_runtime(monkeypatch):
    created = []

    def factory(*args, **kwargs):
        broker = _FakeBroker(*args, **kwargs)
        created.append(broker)
        return broker

    monkeypatch.setattr("proxybroker.cli.asyncio", _FakeAsyncio)
    monkeypatch.setattr("proxybroker.cli.Broker", factory)
    return created


def test_cli_serve_dispatches_options_and_prints_endpoint(monkeypatch, capsys):
    created = _patch_cli_runtime(monkeypatch)

    cli(
        [
            "serve",
            "--types",
            "HTTP",
            "--host",
            "127.0.0.1",
            "--port",
            "18080",
            "--strategy",
            "fastest",
            "--min-queue",
            "2",
        ]
    )

    assert "Server started at http://127.0.0.1:18080" in capsys.readouterr().out
    assert len(created) == 1
    assert len(created[0].serve_calls) == 1
    assert created[0].serve_calls[0]["strategy"] == "fastest"
    assert created[0].serve_calls[0]["min_queue"] == 2
    assert created[0].stopped is True


def test_cli_serve_wires_max_tries(monkeypatch):
    created = _patch_cli_runtime(monkeypatch)

    cli(
        [
            "serve",
            "--types",
            "HTTP",
            "--host",
            "127.0.0.1",
            "--max-tries",
            "7",
        ]
    )

    assert created[0].serve_calls[0]["max_tries"] == 7


def test_cli_update_geo_is_explicitly_unsupported(capsys):
    with pytest.raises(SystemExit) as exc:
        cli(["update-geo"])

    assert exc.value.code == 2
    assert "unsupported" in capsys.readouterr().err


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.10", "::"])
def test_cli_serve_rejects_non_loopback_host_without_opt_in(monkeypatch, host):
    _patch_cli_runtime(monkeypatch)

    with pytest.raises(SystemExit) as exc:
        cli(["serve", "--types", "HTTP", "--host", host])

    assert exc.value.code == 2


def test_cli_serve_allows_non_loopback_host_with_opt_in(monkeypatch):
    created = _patch_cli_runtime(monkeypatch)

    cli(["serve", "--types", "HTTP", "--host", "0.0.0.0", "--allow-remote"])

    assert len(created) == 1
    assert len(created[0].serve_calls) == 1


async def _control_request(path, port):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(
        ("GET http://proxycontrol%s HTTP/1.1\r\nHost: proxycontrol\r\n\r\n" % path).encode()
    )
    await writer.drain()
    response = await asyncio.wait_for(reader.read(1024), 2)
    writer.close()
    await writer.wait_closed()
    return response


@pytest.mark.asyncio
async def test_serve_control_api_removes_proxy_from_pool():
    server = Server("127.0.0.1", 0, asyncio.Queue())
    server._proxy_pool.put(Proxy("1.2.3.4", 8080))

    async with server:
        assert len(server._proxy_pool._newcomers) == 1
        port = server._server.sockets[0].getsockname()[1]
        response = await _control_request("/api/remove/1.2.3.4:8080", port)

        assert response.startswith(b"HTTP/1.1 204 No Content")
        assert server._proxy_pool._newcomers == []


@pytest.mark.asyncio
async def test_serve_control_api_history_missing_returns_204():
    server = Server("127.0.0.1", 0, asyncio.Queue())

    async with server:
        port = server._server.sockets[0].getsockname()[1]
        response = await _control_request(
            "/api/history/url:http://example.invalid/never-seen", port
        )

        assert response.startswith(b"HTTP/1.1 204 No Content")
