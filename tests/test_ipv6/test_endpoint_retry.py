#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Endpoint retry (IPv6)
---------------------

`IPv6DatagramServer` creates, joins and binds its socket inside the retry
loop, so a port that is in use is retried (and eventually raised from
`ready()`) rather than raised from the constructor.
"""

import asyncio
import errno
import socket
import struct

import pytest

from bacpypes3.ipv6 import IPv6DatagramServer
from bacpypes3.pdu import IPv6Address

FAST = {"retry_interval": 0.01}


def _ipv6_multicast_available() -> bool:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as s:
            s.setsockopt(
                socket.IPPROTO_IPV6,
                socket.IPV6_JOIN_GROUP,
                struct.pack("16sI", socket.inet_pton(socket.AF_INET6, "ff02::bac0"), 0),
            )
            s.bind(("::1", 0))
        return True
    except OSError:
        return False


pytestmark = pytest.mark.skipif(
    not _ipv6_multicast_available(), reason="needs IPv6 loopback and multicast"
)


def hold_port() -> socket.socket:
    s = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
    s.bind(("::1", 0))
    return s


async def test_retry_count_exhausted(capsys):
    holder = hold_port()
    port = holder.getsockname()[1]
    try:
        # the constructor no longer raises
        server = IPv6DatagramServer(IPv6Address(f"[::1]:{port}"), retry_count=2, **FAST)
        with pytest.raises(OSError) as exc_info:
            await server.ready()
        assert exc_info.value.errno == errno.EADDRINUSE
        server.close()
    finally:
        holder.close()

    err = capsys.readouterr().err
    assert err.count("retrying every") == 1
    assert err.count("giving up after 2 attempt(s)") == 1


async def test_retry_until_released():
    holder = hold_port()
    port = holder.getsockname()[1]

    server = IPv6DatagramServer(IPv6Address(f"[::1]:{port}"), **FAST)
    await asyncio.sleep(0.05)
    assert server.transport is None
    holder.close()

    await asyncio.wait_for(server.ready(), 2.0)
    assert server.transport is not None
    server.close()


@pytest.mark.skipif(
    not hasattr(socket, "SO_REUSEPORT"), reason="needs SO_REUSEPORT"
)
async def test_exclusive_by_default():
    """Without reuse_port a second server on the same port can't bind."""
    holder = hold_port()
    port = holder.getsockname()[1]
    holder.close()

    first = IPv6DatagramServer(IPv6Address(f"[::1]:{port}"), retry_count=1, **FAST)
    second = IPv6DatagramServer(IPv6Address(f"[::1]:{port}"), retry_count=1, **FAST)
    try:
        await first.ready()
        with pytest.raises(OSError) as exc_info:
            await second.ready()
        assert exc_info.value.errno == errno.EADDRINUSE
    finally:
        first.close()
        second.close()


@pytest.mark.skipif(
    not hasattr(socket, "SO_REUSEPORT"), reason="needs SO_REUSEPORT"
)
async def test_reuse_port_shares():
    """With reuse_port both servers bind the same port."""
    holder = hold_port()
    port = holder.getsockname()[1]
    holder.close()

    first = IPv6DatagramServer(
        IPv6Address(f"[::1]:{port}"), reuse_port=True, retry_count=1, **FAST
    )
    second = IPv6DatagramServer(
        IPv6Address(f"[::1]:{port}"), reuse_port=True, retry_count=1, **FAST
    )
    try:
        await first.ready()
        await second.ready()
        assert first.transport is not None
        assert second.transport is not None
    finally:
        first.close()
        second.close()


async def test_close_cancels_retry():
    holder = hold_port()
    port = holder.getsockname()[1]
    try:
        server = IPv6DatagramServer(IPv6Address(f"[::1]:{port}"), **FAST)
        tasks = list(server._transport_tasks)
        await asyncio.sleep(0.03)
        server.close()
        await asyncio.sleep(0.03)
        assert all(task.cancelled() for task in tasks)
    finally:
        holder.close()
