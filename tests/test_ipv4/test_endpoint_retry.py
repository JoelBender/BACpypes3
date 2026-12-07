#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Endpoint retry
--------------

`IPv4DatagramServer` binds its socket(s) in tasks that retry when the bind
fails (the interface isn't up yet, or the port is still held by another
process).  These tests use real sockets on 127.0.0.0/8 with tiny retry
intervals to check that:

- the first failure is reported on stderr, once,
- a non-zero retry count gives up and `ready()` raises the OSError,
- the default (zero) keeps retrying until the port is released,
- the unicast socket is exclusive unless `reuse_port` is set,
- the broadcast socket is always shared,
- `close()` cancels a pending retry.
"""

import asyncio
import errno
import os
import socket

import pytest

from bacpypes3.app import Application
from bacpypes3.ipv4 import IPv4DatagramServer
from bacpypes3.pdu import IPv4Address
from bacpypes3.settings import os_settings, settings

# Linux-only behaviour, Windows has no SO_REUSEPORT and no broadcast socket
pytestmark = pytest.mark.skipif(
    os.name == "nt" or not hasattr(socket, "SO_REUSEPORT"),
    reason="needs SO_REUSEPORT",
)

FAST = {"retry_interval": 0.01}


def can_bind(*hosts: str) -> bool:
    """True if a UDP socket can be bound to each host (macOS has only
    127.0.0.1 on loopback and refuses to bind broadcast addresses)."""
    for host in hosts:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind((host, 0))
        except OSError:
            return False
        finally:
            sock.close()
    return True


def free_port(host: str = "127.0.0.1") -> int:
    """Return a UDP port that is currently free."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


def hold_port(host: str, port: int) -> socket.socket:
    """Bind a plain (exclusive) socket to the address."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((host, port))
    return s


async def test_retry_count_exhausted(capsys):
    port = free_port()
    holder = hold_port("127.0.0.1", port)
    try:
        server = IPv4DatagramServer(
            IPv4Address(f"127.0.0.1:{port}"), retry_count=3, **FAST
        )
        with pytest.raises(OSError) as exc_info:
            await server.ready()
        assert exc_info.value.errno == errno.EADDRINUSE
        assert server._endpoint_error is exc_info.value

        # still raises on later calls (and so does indication)
        with pytest.raises(OSError):
            await server.ready()
        server.close()
    finally:
        holder.close()

    err = capsys.readouterr().err
    assert err.count("retrying every") == 1
    assert err.count("giving up after 3 attempt(s)") == 1


async def test_retry_until_released(capsys):
    port = free_port()
    holder = hold_port("127.0.0.1", port)

    server = IPv4DatagramServer(IPv4Address(f"127.0.0.1:{port}"), **FAST)
    assert server.retry_count == 0

    # let it fail a few times, then release the port
    await asyncio.sleep(0.05)
    assert server.local_transport is None
    holder.close()

    await asyncio.wait_for(server.ready(), 2.0)
    assert server.local_transport is not None
    server.close()

    # only the first failure is reported
    err = capsys.readouterr().err
    assert err.count("cannot bind UDP") == 1


async def test_exclusive_by_default():
    port = free_port()
    first = IPv4DatagramServer(IPv4Address(f"127.0.0.1:{port}"), **FAST)
    await first.ready()
    try:
        second = IPv4DatagramServer(
            IPv4Address(f"127.0.0.1:{port}"), retry_count=1, **FAST
        )
        with pytest.raises(OSError):
            await second.ready()
        second.close()
    finally:
        first.close()


async def test_reuse_port_shares():
    port = free_port()
    first = IPv4DatagramServer(
        IPv4Address(f"127.0.0.1:{port}"), reuse_port=True, **FAST
    )
    second = IPv4DatagramServer(
        IPv4Address(f"127.0.0.1:{port}"), reuse_port=True, retry_count=1, **FAST
    )
    try:
        await first.ready()
        await second.ready()
    finally:
        first.close()
        second.close()


@pytest.mark.skipif(
    not can_bind("127.0.0.2", "127.255.255.255"),
    reason="cannot bind 127.0.0.2 or the loopback broadcast address",
)
async def test_broadcast_socket_shared():
    """Two stacks on the same subnet and port share the broadcast socket."""
    port = free_port()
    first = IPv4DatagramServer(
        IPv4Address(f"127.0.0.1/8:{port}"), retry_count=1, **FAST
    )
    second = IPv4DatagramServer(
        IPv4Address(f"127.0.0.2/8:{port}"), retry_count=1, **FAST
    )
    try:
        await first.ready()
        await second.ready()
        assert first.broadcast_transport is not None
        assert second.broadcast_transport is not None
    finally:
        first.close()
        second.close()


@pytest.mark.skipif(
    not can_bind("255.255.255.255"),
    reason="cannot bind the limited broadcast address",
)
async def test_wildcard_with_broadcast():
    """A wildcard unicast socket and its broadcast socket don't conflict."""
    port = free_port("0.0.0.0")
    server = IPv4DatagramServer(IPv4Address(f"0.0.0.0/0:{port}"), retry_count=1, **FAST)
    try:
        await server.ready()
        assert server.broadcast_transport is not None
    finally:
        server.close()


async def test_close_cancels_retry():
    port = free_port()
    holder = hold_port("127.0.0.1", port)
    try:
        server = IPv4DatagramServer(IPv4Address(f"127.0.0.1:{port}"), **FAST)
        tasks = list(server._transport_tasks)
        await asyncio.sleep(0.03)

        server.close()
        await asyncio.sleep(0.03)
        assert all(task.cancelled() for task in tasks)
        assert server.local_transport is None
    finally:
        holder.close()


async def test_settings_defaults(monkeypatch):
    monkeypatch.setitem(settings, "reuse_port", True)
    monkeypatch.setitem(settings, "endpoint_retry_interval", 0.25)
    monkeypatch.setitem(settings, "endpoint_retry_count", 7)

    port = free_port()
    server = IPv4DatagramServer(IPv4Address(f"127.0.0.1:{port}"))
    try:
        assert server.reuse_port is True
        assert server.retry_interval == 0.25
        assert server.retry_count == 7
        await server.ready()
    finally:
        server.close()


def test_os_settings(monkeypatch):
    for name in ("reuse_port", "endpoint_retry_interval", "endpoint_retry_count"):
        monkeypatch.setitem(settings, name, settings[name])
    monkeypatch.setenv("BACPYPES_REUSE_PORT", "true")
    monkeypatch.setenv("BACPYPES_ENDPOINT_RETRY_INTERVAL", "0.5")
    monkeypatch.setenv("BACPYPES_ENDPOINT_RETRY_COUNT", "4")
    os_settings()

    assert settings.reuse_port is True
    assert settings.endpoint_retry_interval == 0.5
    assert settings.endpoint_retry_count == 4


async def test_application_ready():
    port = free_port()
    holder = hold_port("127.0.0.1", port)
    try:

        class FakeLinkLayer:
            server = IPv4DatagramServer(
                IPv4Address(f"127.0.0.1:{port}"), retry_count=2, **FAST
            )

        app = Application()
        app.link_layers["fake"] = FakeLinkLayer()
        with pytest.raises(OSError):
            await app.ready()
        FakeLinkLayer.server.close()
    finally:
        holder.close()
