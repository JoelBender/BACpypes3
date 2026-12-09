#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
IPv6 socket options
-------------------

`IPv6DatagramServer` accepts the same `bind_socket` and `reuse_port`
parameters as `IPv4DatagramServer`.  These tests mock the socket module and
`create_datagram_endpoint` so they run without IPv6 multicast support.
"""

import asyncio
import socket
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from bacpypes3 import ipv6
from bacpypes3.ipv6 import IPv6DatagramServer
from bacpypes3.pdu import IPv6Address
from bacpypes3.settings import settings

ADDRESS = "[::1]:47808"


@pytest.fixture
async def endpoints(monkeypatch):
    """Record the calls to create_datagram_endpoint."""
    calls = []

    async def create_endpoint(factory, **kwargs):
        calls.append(kwargs)
        transport = Mock(spec=asyncio.DatagramTransport)
        protocol = factory()
        protocol.connection_made(transport)
        return transport, protocol

    monkeypatch.setattr(
        asyncio.get_running_loop(), "create_datagram_endpoint", create_endpoint
    )
    return calls


@pytest.fixture
def created_sockets(monkeypatch):
    """Replace the socket module seen by bacpypes3.ipv6 so create_socket()
    builds mock sockets, and record them."""
    created = []

    def fake_socket(*args, **kwargs):
        sock = Mock(spec=socket.socket)
        created.append(sock)
        return sock

    proxy = SimpleNamespace(
        **{name: getattr(socket, name) for name in dir(socket) if name.isupper()},
        inet_pton=socket.inet_pton,
        socket=fake_socket,
    )
    monkeypatch.setattr(ipv6, "socket", proxy)
    return created


def reuse_port_set(sock: Mock) -> bool:
    return any(
        call.args[:2] == (socket.SOL_SOCKET, socket.SO_REUSEPORT)
        for call in sock.setsockopt.call_args_list
    )


async def test_supplied_socket_used_as_is(endpoints, created_sockets):
    """A caller's socket is handed to asyncio untouched."""
    caller_socket = Mock(spec=socket.socket)
    server = IPv6DatagramServer(IPv6Address(ADDRESS), bind_socket=caller_socket)
    try:
        await server.ready()
        assert endpoints == [{"sock": caller_socket}]
        assert server.transport is not None

        # no socket created, and the caller's socket isn't joined to a group
        assert created_sockets == []
        caller_socket.setsockopt.assert_not_called()
        caller_socket.bind.assert_not_called()
    finally:
        server.close()


async def test_supplied_socket_not_retried(monkeypatch):
    """A failure with a caller's socket is raised, even with retry_count=0."""
    attempts = []

    async def create_endpoint(factory, **kwargs):
        attempts.append(kwargs)
        raise OSError("bad socket")

    monkeypatch.setattr(
        asyncio.get_running_loop(), "create_datagram_endpoint", create_endpoint
    )
    server = IPv6DatagramServer(
        IPv6Address(ADDRESS),
        bind_socket=Mock(spec=socket.socket),
        retry_count=0,
        retry_interval=0.01,
    )
    try:
        with pytest.raises(OSError, match="bad socket"):
            await asyncio.wait_for(server.ready(), 1.0)
        assert len(attempts) == 1
    finally:
        server.close()


@pytest.mark.parametrize(
    "setting, argument, expected",
    [
        (False, None, False),  # exclusive by default
        (True, None, True),  # from the setting
        (False, True, True),  # argument overrides the setting
        (True, False, False),
    ],
)
async def test_reuse_port(
    monkeypatch, endpoints, created_sockets, setting, argument, expected
):
    monkeypatch.setitem(settings, "reuse_port", setting)
    server = IPv6DatagramServer(IPv6Address(ADDRESS), reuse_port=argument)
    try:
        await server.ready()
        assert server.reuse_port is expected
        assert len(created_sockets) == 1
        assert reuse_port_set(created_sockets[0]) is expected
        assert endpoints == [{"sock": created_sockets[0]}]
    finally:
        server.close()


async def test_reuse_port_ignored_on_windows(monkeypatch, endpoints, created_sockets):
    monkeypatch.setattr(ipv6, "os", SimpleNamespace(name="nt"))
    server = IPv6DatagramServer(IPv6Address(ADDRESS), reuse_port=True)
    try:
        await server.ready()
        assert server.reuse_port is False
        assert not reuse_port_set(created_sockets[0])
    finally:
        server.close()
