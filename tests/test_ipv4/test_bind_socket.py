"""Custom sockets belong to the local endpoint, never to two transports."""

import asyncio
import socket
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from bacpypes3 import ipv4
from bacpypes3.ipv4.app import NormalApplication
from bacpypes3.ipv4.link import BBMDLinkLayer, ForeignLinkLayer, NormalLinkLayer
from bacpypes3.object import DeviceObject
from bacpypes3.pdu import IPv4Address, LocalBroadcast, PDU


@pytest.mark.parametrize("platform", ["posix", "nt"])
@pytest.mark.parametrize("supplied_socket", [False, True])
@pytest.mark.parametrize(
    "address_text",
    ["192.0.2.1:0", "192.0.2.1:47808", "192.0.2.1/24:47808"],
    ids=["ephemeral", "host", "subnet"],
)
async def test_normal_application_socket_ownership(
    monkeypatch, platform, supplied_socket, address_text
):
    """Exercise the application down to asyncio without binding real interfaces."""
    # Patch only the IPv4 module's platform view, not the process-wide os.name.
    monkeypatch.setattr(ipv4, "os", SimpleNamespace(name=platform))
    address = IPv4Address(address_text)
    caller_socket = Mock(spec=socket.socket) if supplied_socket else None
    if caller_socket is not None:
        caller_socket.getsockname.return_value = address.addrTuple

    endpoints = []

    async def create_endpoint(factory, **kwargs):
        endpoint_socket = kwargs.get("sock")
        if endpoint_socket is None:
            endpoint_socket = Mock(spec=socket.socket)
            endpoint_socket.getsockname.return_value = kwargs["local_addr"]

        # asyncio takes ownership of a socket; a second transport is invalid.
        assert all(endpoint_socket is not sock for sock, _, _ in endpoints)
        transport = Mock(spec=asyncio.DatagramTransport)
        transport.get_extra_info.return_value = endpoint_socket
        protocol = factory()
        protocol.connection_made(transport)
        endpoints.append((endpoint_socket, transport, kwargs))
        return transport, protocol

    monkeypatch.setattr(
        asyncio.get_running_loop(), "create_datagram_endpoint", create_endpoint
    )
    app = NormalApplication(
        DeviceObject(objectIdentifier=("device", 1), objectName="socket-test"),
        address,
        bind_socket=caller_socket,
    )
    server = app.normal.server
    try:
        await asyncio.gather(*server._transport_tasks)
        assert server.local_transport is endpoints[0][1]
        assert server._local_transport_ready.is_set()
        if supplied_socket:
            assert endpoints[0][0] is caller_socket
            assert endpoints[0][2] == {"sock": caller_socket}
        else:
            # the unicast socket is exclusive by default (settings.reuse_port)
            assert endpoints[0][2] == {
                "local_addr": address.addrTuple,
                "allow_broadcast": True,
                "reuse_port": False,
            }

        if supplied_socket:
            # a supplied socket is unicast only, no broadcasts on any platform
            assert len(endpoints) == 1
            assert server.broadcast_address is None
            assert server.broadcast_transport is None
        elif platform == "nt":
            assert len(endpoints) == 1
            assert server.broadcast_transport is server.local_transport
        elif address_text == "192.0.2.1/24:47808":
            assert len(endpoints) == 2
            assert server.broadcast_transport is endpoints[1][1]
            assert endpoints[1][2] == {
                "local_addr": address.addrBroadcastTuple,
                "allow_broadcast": True,
                "reuse_port": True,
            }
            assert isinstance(server.broadcast_protocol.destination, LocalBroadcast)
        else:
            assert len(endpoints) == 1
            assert server.broadcast_transport is None
    finally:
        app.close()

    for _, transport, _ in endpoints:
        transport.close.assert_called()


@pytest.mark.parametrize(
    "link_layer_class", [NormalLinkLayer, ForeignLinkLayer, BBMDLinkLayer]
)
async def test_link_layer_socket(monkeypatch, link_layer_class):
    """Every IPv4 link layer hands a caller's socket to its datagram server."""
    address = IPv4Address("192.0.2.1:47808")
    caller_socket = Mock(spec=socket.socket)
    caller_socket.getsockname.return_value = address.addrTuple

    calls = []

    async def create_endpoint(factory, **kwargs):
        calls.append(kwargs)
        transport = Mock(spec=asyncio.DatagramTransport)
        transport.get_extra_info.return_value = caller_socket
        protocol = factory()
        protocol.connection_made(transport)
        return transport, protocol

    monkeypatch.setattr(
        asyncio.get_running_loop(), "create_datagram_endpoint", create_endpoint
    )
    link_layer = link_layer_class(address, bind_socket=caller_socket)
    try:
        await link_layer.server.ready()
        assert calls == [{"sock": caller_socket}]
    finally:
        link_layer.close()


@pytest.mark.parametrize(
    "link_layer_class, no_broadcast, expected_endpoints",
    [
        # the defaults: only a foreign device skips the broadcast socket
        (NormalLinkLayer, None, 2),
        (ForeignLinkLayer, None, 1),
        (BBMDLinkLayer, None, 2),
        # explicitly off
        (NormalLinkLayer, True, 1),
        (ForeignLinkLayer, True, 1),
        (BBMDLinkLayer, True, 1),
        # explicitly on
        (NormalLinkLayer, False, 2),
        (ForeignLinkLayer, False, 2),
        (BBMDLinkLayer, False, 2),
    ],
)
async def test_link_layer_no_broadcast(
    monkeypatch, link_layer_class, no_broadcast, expected_endpoints
):
    """The link layers pass no_broadcast to the datagram server."""
    # Linux-style platform, so a subnet address needs a broadcast socket
    monkeypatch.setattr(ipv4, "os", SimpleNamespace(name="posix"))
    address = IPv4Address("192.0.2.1/24:47808")

    calls = []

    async def create_endpoint(factory, **kwargs):
        calls.append(kwargs)
        endpoint_socket = Mock(spec=socket.socket)
        endpoint_socket.getsockname.return_value = kwargs["local_addr"]
        transport = Mock(spec=asyncio.DatagramTransport)
        transport.get_extra_info.return_value = endpoint_socket
        protocol = factory()
        protocol.connection_made(transport)
        return transport, protocol

    monkeypatch.setattr(
        asyncio.get_running_loop(), "create_datagram_endpoint", create_endpoint
    )
    kwargs = {} if no_broadcast is None else {"no_broadcast": no_broadcast}
    link_layer = link_layer_class(address, **kwargs)
    try:
        await link_layer.server.ready()
        assert len(calls) == expected_endpoints
        if expected_endpoints == 1:
            assert link_layer.server.broadcast_address is None
            assert link_layer.server.broadcast_transport is None
        else:
            assert calls[1]["local_addr"] == address.addrBroadcastTuple
            assert link_layer.server.broadcast_transport is not None
    finally:
        link_layer.close()


def _fake_endpoints(monkeypatch):
    """Replace create_datagram_endpoint, returning the list of endpoints made."""
    endpoints = []

    async def create_endpoint(factory, **kwargs):
        endpoint_socket = kwargs.get("sock")
        if endpoint_socket is None:
            endpoint_socket = Mock(spec=socket.socket)
            endpoint_socket.getsockname.return_value = kwargs["local_addr"]

        # asyncio takes ownership of a socket; a second transport is invalid.
        assert all(endpoint_socket is not sock for sock, _, _ in endpoints)
        transport = Mock(spec=asyncio.DatagramTransport)
        transport.get_extra_info.return_value = endpoint_socket
        protocol = factory()
        protocol.connection_made(transport)
        endpoints.append((endpoint_socket, transport, kwargs))
        return transport, protocol

    monkeypatch.setattr(
        asyncio.get_running_loop(), "create_datagram_endpoint", create_endpoint
    )
    return endpoints


def _caller_socket(addr_tuple):
    sock = Mock(spec=socket.socket)
    sock.getsockname.return_value = addr_tuple
    return sock


@pytest.mark.parametrize("platform", ["posix", "nt"])
async def test_supplied_socket_is_unicast_only(monkeypatch, platform):
    """Issue #147: a supplied socket sends unicast, broadcasts are refused."""
    monkeypatch.setattr(ipv4, "os", SimpleNamespace(name=platform))
    endpoints = _fake_endpoints(monkeypatch)
    address = IPv4Address("192.0.2.1/24:47808")
    caller_socket = _caller_socket(address.addrTuple)

    server = ipv4.IPv4DatagramServer(address, bind_socket=caller_socket)
    try:
        await server.ready()
        assert len(endpoints) == 1
        assert server.broadcast_transport is None
        assert isinstance(server.local_protocol.destination, IPv4Address)

        # every send works, not just the first
        for _ in range(2):
            await server.indication(
                PDU(b"unicast", destination=IPv4Address("192.0.2.99:47808"))
            )
        assert server.local_transport.sendto.call_count == 2

        with pytest.raises(RuntimeError, match="no broadcast"):
            await server.indication(PDU(b"broadcast", destination=LocalBroadcast()))
    finally:
        server.close()


@pytest.mark.parametrize("platform", ["posix", "nt"])
async def test_supplied_broadcast_socket(monkeypatch, platform):
    """A supplied broadcast socket backs the broadcast endpoint on any platform."""
    monkeypatch.setattr(ipv4, "os", SimpleNamespace(name=platform))
    endpoints = _fake_endpoints(monkeypatch)
    address = IPv4Address("192.0.2.1/24:47808")
    caller_socket = _caller_socket(address.addrTuple)
    broadcast_socket = _caller_socket(address.addrBroadcastTuple)

    server = ipv4.IPv4DatagramServer(
        address, bind_socket=caller_socket, bind_broadcast_socket=broadcast_socket
    )
    try:
        await server.ready()
        assert [kwargs for _, _, kwargs in endpoints] == [
            {"sock": caller_socket},
            {"sock": broadcast_socket},
        ]
        assert server.local_transport is endpoints[0][1]
        assert server.broadcast_transport is endpoints[1][1]
        assert isinstance(server.local_protocol.destination, IPv4Address)
        assert isinstance(server.broadcast_protocol.destination, LocalBroadcast)

        # broadcasts go out the unicast socket to the subnet broadcast address
        await server.indication(PDU(b"broadcast", destination=LocalBroadcast()))
        server.local_transport.sendto.assert_called_once_with(
            b"broadcast", address.addrBroadcastTuple
        )
    finally:
        server.close()

    for _, transport, _ in endpoints:
        transport.close.assert_called()


@pytest.mark.parametrize(
    "address_text, kwargs, message",
    [
        ("192.0.2.1/24:47808", {"bind_socket": None}, "requires bind_socket"),
        ("192.0.2.1/24:47808", {"no_broadcast": True}, "conflicts with no_broadcast"),
        ("192.0.2.1:47808", {}, "requires an address with a subnet mask"),
        ("192.0.2.1/24:47808", {"same_socket": True}, "different socket"),
    ],
    ids=["no-unicast-socket", "no-broadcast", "no-subnet", "same-socket"],
)
async def test_supplied_broadcast_socket_errors(
    monkeypatch, address_text, kwargs, message
):
    """Combinations that cannot work are rejected before any endpoint is made."""
    endpoints = _fake_endpoints(monkeypatch)
    address = IPv4Address(address_text)
    caller_socket = _caller_socket(address.addrTuple)
    broadcast_socket = _caller_socket(address.addrBroadcastTuple)

    server_kwargs = {
        "bind_socket": kwargs.get("bind_socket", caller_socket),
        "bind_broadcast_socket": (
            caller_socket if kwargs.get("same_socket") else broadcast_socket
        ),
        "no_broadcast": kwargs.get("no_broadcast", False),
    }
    with pytest.raises(ValueError, match=message):
        ipv4.IPv4DatagramServer(address, **server_kwargs)
    assert endpoints == []


@pytest.mark.parametrize(
    "link_layer_class", [NormalLinkLayer, BBMDLinkLayer]
)
async def test_link_layer_broadcast_socket(monkeypatch, link_layer_class):
    """The Normal and BBMD link layers pass a broadcast socket to the server."""
    monkeypatch.setattr(ipv4, "os", SimpleNamespace(name="posix"))
    endpoints = _fake_endpoints(monkeypatch)
    address = IPv4Address("192.0.2.1/24:47808")
    caller_socket = _caller_socket(address.addrTuple)
    broadcast_socket = _caller_socket(address.addrBroadcastTuple)

    link_layer = link_layer_class(
        address, bind_socket=caller_socket, bind_broadcast_socket=broadcast_socket
    )
    try:
        await link_layer.server.ready()
        assert [kwargs for _, _, kwargs in endpoints] == [
            {"sock": caller_socket},
            {"sock": broadcast_socket},
        ]
    finally:
        link_layer.close()
