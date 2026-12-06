"""Synthetic CONNECT smoke test: proves the code path without a free source."""

import asyncio

import pytest

from proxybroker.proxy import Proxy
from proxybroker.server import Server


@pytest.mark.asyncio
async def test_https_connect_path_tunnels_through_upstream():
    async def upstream(reader, writer):
        request = await reader.read(65536)
        assert request.startswith(b"CONNECT example.invalid:443 HTTP/1.1")
        writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await writer.drain()
        await reader.read()
        writer.close()

    source = await asyncio.start_server(upstream, "127.0.0.1", 0)
    source_port = source.sockets[0].getsockname()[1]

    proxy = Proxy("127.0.0.1", source_port)
    proxy.types = {"HTTPS": None}
    server = Server("127.0.0.1", 0, asyncio.Queue(), min_queue=0)
    server._proxy_pool.put(proxy)

    async with server:
        server_port = server._server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", server_port)
        writer.write(
            b"CONNECT example.invalid:443 HTTP/1.1\r\n"
            b"Host: example.invalid:443\r\n\r\n"
        )
        await writer.drain()

        response = await asyncio.wait_for(reader.read(1024), 2)
        writer.close()
        await writer.wait_closed()

    source.close()
    await source.wait_closed()

    assert b"200 Connection established" in response
    assert b"X-Proxy-Info: 127.0.0.1:%d" % source_port in response
