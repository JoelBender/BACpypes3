#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Test BACnet/SC Hub Function
---------------------------

The hub function (Clauses AB.5.1 and AB.5.3) and its accepting peer state
machine (Clause AB.6.2.3) over real "wss" connections, using the throwaway
PKI from conftest.py.  Most tests drive the hub with raw WebSocket clients so
the forwarded octets can be checked exactly.
"""

import asyncio
import importlib.util
import inspect
import json
import os
import socket
import ssl
import uuid

import pytest
import websockets

from bacpypes3.app import Application
from bacpypes3.basetypes import ErrorCode, SCConnectionState, SCHubConnectorState
from bacpypes3.comm import bind
from bacpypes3.debugging import ModuleLogger, xtob
from bacpypes3.pdu import PDU, Address, SecureConnectAddress, VirtualAddress
from bacpypes3.primitivedata import ObjectIdentifier
from bacpypes3.sc.bvll import (
    LPCI,
    AddressResolution,
    BVLLCodec,
    ConnectAccept,
    ConnectRequest,
    DisconnectACK,
    DisconnectRequest,
    EncapsulatedNPDU,
    HeaderOption,
    HeartbeatACK,
    HeartbeatRequest,
    HelloHeaderOption,
    Result,
)
from bacpypes3.sc.hub import (
    HUB_MINIMUM_BVLC_LENGTH,
    HubConnectionState,
    SCHubFunction,
    parse_binding,
)
from bacpypes3.sc.service import (
    HUB_SUBPROTOCOL,
    HubConnectorState,
    SCBVLLServiceAccessPoint,
    SCHubConnector,
)
from bacpypes3.sc.tls import create_ssl_context
from bacpypes3.settings import settings

from .test_hub_connector import decode, wait_for
from .test_node_operation import Capture

# some debugging
_debug = 0
_log = ModuleLogger(globals())

HUB_VMAC = SecureConnectAddress(xtob("02A0B0C0D0E0"))
HUB_UUID = uuid.UUID("4b1f8f0e-2a6c-4d3e-9b7a-5c0d1e2f3a40")

VMAC_A = xtob("020000000001")
VMAC_B = xtob("020000000002")
VMAC_C = xtob("020000000003")


def node_context(pki, name="node"):
    return create_ssl_context(
        pki[f"{name}.pem"], pki[f"{name}-key.pem"], pki["int.pem"]
    )


@pytest.fixture
async def hub(pki):
    hub = SCHubFunction(
        create_ssl_context(
            pki["hub.pem"], pki["hub-key.pem"], pki["int.pem"], server_side=True
        ),
        "127.0.0.1:0",
        HUB_UUID,
        local_vmac=lambda: HUB_VMAC,
        connect_wait_timeout=0.3,
        disconnect_wait_timeout=0.3,
        inactivity_timeout=None,
    )
    hub.status = []
    hub.on_status_change = lambda connections, failed: hub.status.append(
        (connections, failed)
    )
    await hub.start()
    port = hub._server.sockets[0].getsockname()[1]
    hub.uri = f"wss://127.0.0.1:{port}/"
    yield hub
    await hub.close()


class RawNode:
    """A hub connection made by hand."""

    def __init__(self, vmac, device_uuid=None):
        self.vmac = vmac
        self.device_uuid = device_uuid or uuid.uuid4()
        self.ws = None

    async def open(self, hub, pki, name="node"):
        self.ws = await websockets.connect(
            hub.uri,
            ssl=node_context(pki, name),
            subprotocols=[websockets.Subprotocol(HUB_SUBPROTOCOL)],
            ping_interval=None,
        )
        return self

    async def connect(self, hub, pki, name="node", message_id=0x0101):
        await self.open(hub, pki, name)
        request = ConnectRequest(
            vmac_address=VirtualAddress(self.vmac),
            device_uuid=self.device_uuid,
            maximum_bvlc_length=1497,
            maximum_npdu_length=1476,
        )
        request.bvlcMessageID = message_id
        await self.send(request)
        return await self.recv()

    async def send(self, lpdu_or_octets):
        if not isinstance(lpdu_or_octets, (bytes, bytearray)):
            lpdu_or_octets = bytes(lpdu_or_octets.encode().pduData)
        await self.ws.send(lpdu_or_octets)

    async def recv_octets(self, timeout=1.0):
        return await asyncio.wait_for(self.ws.recv(), timeout)

    async def recv(self, timeout=1.0):
        return decode(await self.recv_octets(timeout))

    async def nothing(self, timeout=0.1):
        with pytest.raises(asyncio.TimeoutError):
            await self.recv_octets(timeout)

    async def close(self):
        if self.ws is not None:
            await self.ws.close()


async def nodes(hub, pki, *vmacs):
    connected = []
    for vmac in vmacs:
        node = RawNode(vmac)
        accept = await node.connect(hub, pki)
        assert isinstance(accept, ConnectAccept)
        connected.append(node)
    await wait_for(lambda: len(hub.by_vmac) == len(vmacs))
    return connected


def npdu(destination, message_id=0x1234, payload=b"\x01\x20"):
    lpdu = EncapsulatedNPDU(payload)
    lpdu.bvlcMessageID = message_id
    lpdu.bvlcDestinationVirtualAddress = VirtualAddress(destination)
    return lpdu


#
#   Connection establishment (Clause AB.6.2.3)
#


async def test_connect_accept(hub, pki):
    node = RawNode(VMAC_A)
    accept = await node.connect(hub, pki, message_id=0x4242)

    # a response, so the same Message ID, and the VMAC and Device UUID of the
    # hosting network port and device (Clause AB.5.3.1)
    assert isinstance(accept, ConnectAccept)
    assert accept.bvlcMessageID == 0x4242
    assert accept.vmac_address.addrAddr == HUB_VMAC.addrAddr
    assert accept.device_uuid == HUB_UUID
    assert accept.maximum_bvlc_length >= HUB_MINIMUM_BVLC_LENGTH
    assert accept.maximum_npdu_length >= 1497
    assert [type(option) for option in accept.bvlcDestinationOptions] == [
        HelloHeaderOption
    ]

    await wait_for(lambda: hub.status)
    connections, failed = hub.status[-1]
    assert len(connections) == 1
    assert connections[0].connectionState == SCConnectionState.connected
    assert connections[0].peerVMAC == VMAC_A
    assert connections[0].peerUUID == node.device_uuid.bytes
    assert failed == []
    await node.close()


async def test_duplicate_vmac(hub, pki):
    (first,) = await nodes(hub, pki, VMAC_A)

    second = RawNode(VMAC_A)
    nak = await second.connect(hub, pki, "node2", message_id=0x0505)
    assert isinstance(nak, Result)
    assert nak.result_code == 0x01
    assert nak.result_function == LPCI.connectRequest
    assert nak.error_code == ErrorCode.nodeDuplicateVmac
    assert nak.bvlcMessageID == 0x0505
    await second.ws.wait_closed()

    # the first connection is unaffected, the failure is recorded
    assert hub.by_vmac[VMAC_A].device_uuid == first.device_uuid.bytes
    _, failed = hub.status[-1]
    assert len(failed) == 1
    assert failed[0].error.errorCode == ErrorCode.nodeDuplicateVmac
    assert failed[0].peerVMAC == VMAC_A
    await first.close()


async def test_known_uuid_replaces_connection(hub, pki):
    (first,) = await nodes(hub, pki, VMAC_A)

    # the same device again, with a new VMAC
    second = RawNode(VMAC_B, first.device_uuid)
    accept = await second.connect(hub, pki)
    assert isinstance(accept, ConnectAccept)

    # the previous connection is disconnected
    request = await first.recv()
    assert isinstance(request, DisconnectRequest)
    ack = DisconnectACK()
    ack.bvlcMessageID = request.bvlcMessageID
    await first.send(ack)
    await first.ws.wait_closed()

    assert list(hub.by_vmac) == [VMAC_B]
    await second.close()


async def test_invalid_vmac_rejected(hub, pki):
    node = RawNode(xtob("FFFFFFFFFFFF"))
    nak = await node.connect(hub, pki)
    assert isinstance(nak, Result)
    assert nak.error_code == ErrorCode.parameterOutOfRange
    await node.ws.wait_closed()


async def test_connect_wait_timeout(hub, pki):
    node = await RawNode(VMAC_A).open(hub, pki)
    await asyncio.wait_for(node.ws.wait_closed(), 2)
    _, failed = hub.status[-1]
    assert failed[0].error.errorCode == ErrorCode.timeout


async def test_subprotocol_required(hub, pki):
    with pytest.raises(websockets.exceptions.InvalidStatus):
        await websockets.connect(hub.uri, ssl=node_context(pki))


#
#   Forwarding (Clauses AB.5.3.2 and AB.5.3.3)
#


async def test_unicast_forwarded(hub, pki):
    a, b = await nodes(hub, pki, VMAC_A, VMAC_B)

    # destination options are forwarded unaltered (Clause AB.3.1.3)
    lpdu = npdu(VMAC_B)
    lpdu.bvlcDestinationOptions = [HeaderOption(option_type=12, header_data=b"xy")]
    sent = bytes(lpdu.encode().pduData)
    await a.send(sent)

    octets = await b.recv_octets()
    received = decode(octets)
    assert isinstance(received, EncapsulatedNPDU)
    assert received.bvlcMessageID == 0x1234
    assert received.bvlcOriginatingVirtualAddress.addrAddr == VMAC_A
    assert received.bvlcDestinationVirtualAddress is None
    assert received.pduData == b"\x01\x20"

    # only the addresses differ: the destination was removed and the origin
    # inserted, the options and payload are the same octets
    assert octets[0] == sent[0]
    assert octets[2:4] == sent[2:4]
    assert octets[4:10] == VMAC_A
    assert octets[10:] == sent[10:]
    await a.nothing()

    await a.close()
    await b.close()


async def test_originating_vmac_replaced(hub, pki):
    a, b = await nodes(hub, pki, VMAC_A, VMAC_B)
    lpdu = npdu(VMAC_B)
    lpdu.bvlcOriginatingVirtualAddress = VirtualAddress(VMAC_C)
    await a.send(lpdu)

    received = await b.recv()
    assert received.bvlcOriginatingVirtualAddress.addrAddr == VMAC_A
    await a.close()
    await b.close()


async def test_broadcast_forwarded(hub, pki):
    a, b, c = await nodes(hub, pki, VMAC_A, VMAC_B, VMAC_C)
    await a.send(npdu(SecureConnectAddress.local_broadcast, 0x0777))

    for node in (b, c):
        received = await node.recv()
        assert received.bvlcMessageID == 0x0777
        assert received.bvlcOriginatingVirtualAddress.addrAddr == VMAC_A
        assert (
            received.bvlcDestinationVirtualAddress.addrAddr
            == SecureConnectAddress.local_broadcast
        )

    # never back to the connection it came from
    await a.nothing()
    for node in (a, b, c):
        await node.close()


async def test_unknown_destination_discarded(hub, pki):
    a, b = await nodes(hub, pki, VMAC_A, VMAC_B)
    await a.send(npdu(VMAC_C))
    await a.send(npdu(VMAC_A))  # itself
    await a.nothing()
    await b.nothing()
    await a.close()
    await b.close()


#
#   Messages for the hub function
#


async def test_heartbeat_answered(hub, pki):
    (a,) = await nodes(hub, pki, VMAC_A)
    request = HeartbeatRequest()
    request.bvlcMessageID = 0x0909
    await a.send(request)
    ack = await a.recv()
    assert isinstance(ack, HeartbeatACK)
    assert ack.bvlcMessageID == 0x0909
    await a.close()


async def test_address_resolution_not_supported(hub, pki):
    (a,) = await nodes(hub, pki, VMAC_A)
    request = AddressResolution()
    request.bvlcMessageID = 0x0A0A
    await a.send(request)
    nak = await a.recv()
    assert isinstance(nak, Result)
    assert nak.error_code == ErrorCode.optionalFunctionalityNotSupported
    assert nak.bvlcMessageID == 0x0A0A
    await a.close()


async def test_disconnect_request(hub, pki):
    (a,) = await nodes(hub, pki, VMAC_A)
    request = DisconnectRequest()
    request.bvlcMessageID = 0x0B0B
    await a.send(request)
    ack = await a.recv()
    assert isinstance(ack, DisconnectACK)
    assert ack.bvlcMessageID == 0x0B0B
    await a.ws.wait_closed()

    await wait_for(lambda: not hub.by_vmac)
    connections, _ = hub.status[-1]
    assert connections[0].connectionState == SCConnectionState.notConnected
    assert connections[0].error is None


async def test_closed_without_disconnect(hub, pki):
    (a,) = await nodes(hub, pki, VMAC_A)
    await a.ws.close()
    await wait_for(lambda: not hub.by_vmac)

    # the close status maps to an error code (Clause AB.7.5.5)
    connections, _ = hub.status[-1]
    assert connections[0].connectionState == SCConnectionState.disconnectedWithErrors
    assert connections[0].error.errorCode == ErrorCode.websocketClosedByPeer


async def test_text_frame_closes_with_1003(hub, pki):
    (a,) = await nodes(hub, pki, VMAC_A)
    await a.ws.send("not a BVLC message")
    await a.ws.wait_closed()
    assert a.ws.close_code == 1003


async def test_inactivity_heartbeat(hub, pki):
    hub.inactivity_timeout = 0.1
    hub.heartbeat_ack_timeout = 0.1
    (a,) = await nodes(hub, pki, VMAC_A)

    # tested with a Heartbeat-Request before it is terminated (Clause AB.5.3.1)
    assert isinstance(await a.recv(), HeartbeatRequest)
    assert isinstance(await a.recv(), DisconnectRequest)
    await a.close()


async def test_close_disconnects_nodes(hub, pki):
    (a,) = await nodes(hub, pki, VMAC_A)
    closing = asyncio.ensure_future(hub.close())
    request = await a.recv()
    assert isinstance(request, DisconnectRequest)
    ack = DisconnectACK()
    ack.bvlcMessageID = request.bvlcMessageID
    await a.send(ack)
    await asyncio.wait_for(closing, 2)
    assert hub.connections == []


#
#   Two node stacks through the hub
#


async def test_nodes_exchange_npdus(hub, pki):
    stacks = []
    for vmac, name in ((VMAC_A, "node"), (VMAC_B, "node2")):
        connector = SCHubConnector(
            SecureConnectAddress(vmac),
            uuid.uuid4(),
            hub.uri,
            ssl_context=node_context(pki, name),
        )
        sap = SCBVLLServiceAccessPoint(SecureConnectAddress(vmac))
        capture = Capture()
        bind(capture, sap, BVLLCodec(), connector)
        connector.start()
        stacks.append((connector, capture))
    try:
        for connector, _ in stacks:
            await wait_for(lambda c=connector: c._state == HubConnectorState.CONNECTED)
        (_, capture_a), (_, capture_b) = stacks

        await capture_a.request(PDU(b"\x01\x20", destination=Address(VMAC_B)))
        await wait_for(lambda: capture_b.received)
        assert capture_b.received[0].pduSource.addrAddr == VMAC_A
        assert capture_b.received[0].pduData == b"\x01\x20"

        await capture_b.request(PDU(b"\x01\x00", destination=None))
        await wait_for(lambda: capture_a.received)
        assert capture_a.received[0].pduSource.addrAddr == VMAC_B
        assert capture_b.received[1:] == []
    finally:
        for connector, _ in stacks:
            await connector.close()


#
#   Configuration
#


def test_parse_binding():
    assert parse_binding("4443") == (None, 4443)
    assert parse_binding(":4443") == (None, 4443)
    assert parse_binding("localhost:4443") == ("localhost", 4443)
    assert parse_binding("[::1]:4443") == ("::1", 4443)
    with pytest.raises(ValueError):
        parse_binding("")


def test_ssl_context_required():
    with pytest.raises(ValueError):
        SCHubFunction(None, "4443", HUB_UUID, local_vmac=lambda: HUB_VMAC)


async def test_connection_states(hub, pki):
    (a,) = await nodes(hub, pki, VMAC_A)
    assert hub.by_vmac[VMAC_A].state == HubConnectionState.CONNECTED
    await a.close()


#
#   Binding the listening socket follows the endpoint retry settings
#


def bind_only_context():
    """A server SSL context without credentials, enough to bind the socket,
    a TLS handshake would fail."""
    return ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)


def bind_only_hub(port):
    return SCHubFunction(
        bind_only_context(), f"127.0.0.1:{port}", HUB_UUID, local_vmac=lambda: HUB_VMAC
    )


async def test_listen_gives_up_when_port_in_use(capsys):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen()
        port = holder.getsockname()[1]

        hub = bind_only_hub(port)
        with pytest.raises(OSError):
            await asyncio.wait_for(hub.start(retry_interval=0.01, retry_count=3), 2)
        assert not hub.listening.is_set()

    err = capsys.readouterr().err
    assert f"cannot listen on 127.0.0.1:{port}" in err
    assert "retrying every 0.01s" in err
    assert "giving up after 3 attempt(s)" in err


async def test_listen_retries_until_released(monkeypatch):
    monkeypatch.setitem(settings, "endpoint_retry_interval", 0.01)
    monkeypatch.setitem(settings, "endpoint_retry_count", 0)
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.bind(("127.0.0.1", 0))
    holder.listen()
    port = holder.getsockname()[1]

    hub = bind_only_hub(port)
    start = asyncio.ensure_future(hub.start())
    try:
        # the settings say keep trying
        await asyncio.sleep(0.1)
        assert not start.done()

        holder.close()
        await asyncio.wait_for(start, 2)
        assert hub.listening.is_set()
    finally:
        holder.close()
        start.cancel()
        await hub.close()


#
#   The samples/sc devices, built from their JSON files
#

SAMPLES = os.path.join(os.path.dirname(__file__), "..", "..", "samples", "sc")


def free_port(kind=socket.SOCK_STREAM):
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def broadcast_ipv4_address():
    """Return 'host:port' for an IPv4 router port that can broadcast, the
    host interface with a free UDP port, or skip the test.  The loopback
    interface can't be used, macOS has no broadcast address on lo0 and
    binding 127.255.255.255 fails."""
    try:
        address = Address("host")
    except ValueError as err:
        pytest.skip(f"no host IPv4 interface: {err}")
    if address.addrBroadcastTuple == address.addrTuple:
        pytest.skip("host IPv4 interface has no broadcast address (needs ifaddr)")

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((address.addrTuple[0], 0))
        return f"host:{sock.getsockname()[1]}"


def load_sample(name, hub_port, failover_port=None, directory=SAMPLES):
    """Return the objects of a sample JSON file, using hub_port instead of
    4443 and failover_port (if given) instead of 4445, and the path of its
    private key."""
    with open(os.path.join(directory, name)) as file:
        text = file.read().replace("localhost:4443", f"127.0.0.1:{hub_port}")
    if failover_port is not None:
        text = text.replace("localhost:4445", f"127.0.0.1:{failover_port}")
    config = json.loads(text)
    key = os.path.join(directory, config["BACpypes"]["sc_private_key"])
    return config["application"], key


def load_sample_module(name):
    spec = importlib.util.spec_from_file_location(
        name.replace("-", "_"), os.path.join(SAMPLES, name)
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sample_app(monkeypatch, objects, key):
    # the private key is a setting, each device has its own
    monkeypatch.setitem(settings, "sc_private_key", key)
    return Application.from_json(objects)


def sc_link_layer(app):
    (link_layer,) = [
        link_layer
        for link_layer in app.link_layers.values()
        if hasattr(link_layer, "connector")
    ]
    return link_layer


async def close_apps(apps):
    for app in reversed(apps):
        for link_layer in app.link_layers.values():
            result = link_layer.close()
            if inspect.isawaitable(result):
                await result


@pytest.fixture
def samples():
    if not os.path.exists(os.path.join(SAMPLES, "sc-hub.json")):
        pytest.skip("samples/sc not found")
    return free_port()


async def test_sample_hub_and_node(monkeypatch, samples):
    apps = []
    try:
        hub_app = sample_app(monkeypatch, *load_sample("sc-hub.json", samples))
        apps.append(hub_app)
        hub_link_layer = sc_link_layer(hub_app)

        # the hub function is listening and the hub's own node is connected
        await asyncio.wait_for(hub_app.ready(), 5)
        assert hub_link_layer.hub_function.listening.is_set()
        assert hub_link_layer.connector.connected.is_set()

        node_app = sample_app(monkeypatch, *load_sample("sc-node.json", samples))
        apps.append(node_app)
        await asyncio.wait_for(node_app.ready(), 5)

        # the node finds the hub's device and reads its name
        i_ams = await node_app.who_is(990, 990)
        assert [str(i_am.iAmDeviceIdentifier) for i_am in i_ams] == ["device,990"]
        object_name = await node_app.read_property(
            i_ams[0].pduSource, "device,990", "object-name"
        )
        assert object_name == "SC-Hub"

        # both nodes are on the hub's connection list
        port_object = hub_app.get_object_id(next(iter(hub_app.link_layers)))
        await wait_for(lambda: len(port_object.scHubFunctionConnectionStatus) == 2)
    finally:
        await close_apps(apps)


async def test_sample_node_gives_up_without_hub(monkeypatch, samples):
    """With an endpoint retry count the first hub connection is given up,
    the primary and the failover hub each count as an attempt."""
    monkeypatch.setitem(settings, "endpoint_retry_count", 2)
    apps = []
    try:
        node_app = sample_app(
            monkeypatch, *load_sample("sc-node.json", samples, free_port())
        )
        apps.append(node_app)
        with pytest.raises(ConnectionError):
            await asyncio.wait_for(node_app.ready(), 5)
    finally:
        await close_apps(apps)


async def test_sample_hub_gives_up_when_port_in_use(monkeypatch, samples):
    """A second hub on the same port can't listen, ready() raises the
    OSError after the endpoint retry count."""
    apps = []
    try:
        first = sample_app(monkeypatch, *load_sample("sc-hub.json", samples))
        apps.append(first)
        await asyncio.wait_for(first.ready(), 5)

        monkeypatch.setitem(settings, "endpoint_retry_interval", 0.01)
        monkeypatch.setitem(settings, "endpoint_retry_count", 2)
        second = sample_app(monkeypatch, *load_sample("sc-hub.json", samples))
        apps.append(second)
        with pytest.raises(OSError) as excinfo:
            await asyncio.wait_for(second.ready(), 5)
        assert not isinstance(excinfo.value, ConnectionError)
        assert not sc_link_layer(second).connector._run_task
    finally:
        await close_apps(apps)


async def test_sample_routers(monkeypatch, samples):
    sc_router = load_sample_module("sc-router.py")
    apps = []
    try:
        hub_app = sample_app(monkeypatch, *load_sample("sc-hub.json", samples))
        apps.append(hub_app)
        await asyncio.wait_for(sc_link_layer(hub_app).hub_function.listening.wait(), 5)

        # each router's IPv4 port on its own UDP port, the way sc-router.py
        # sets the address
        routers = []
        for name in ("sc-router-1.json", "sc-router-2.json"):
            objects, key = load_sample(name, samples)
            sc_router.ipv4_port_address(
                sc_router.network_port(objects, "ipv4"),
                broadcast_ipv4_address(),
            )
            routers.append(sample_app(monkeypatch, objects, key))
        apps.extend(routers)

        node_app = sample_app(monkeypatch, *load_sample("sc-node.json", samples))
        apps.append(node_app)
        for app in apps:
            await asyncio.wait_for(sc_link_layer(app).connector.connected.wait(), 5)

        # each router has the networks of its JSON file
        assert [sorted(router.nsap.adapters) for router in routers] == [
            [100, 101],
            [100, 102],
        ]

        # sc-router.py announces its networks when it is connected, router-2
        # learns that network 101 is through router-1
        for router in routers:
            await router.nse.i_am_router_to_network()
        router_1_vmac = sc_link_layer(routers[0]).local_vmac
        for _ in range(200):
            path_info = await routers[1].nsap.router_info_cache.get_path_info(100, 101)
            if path_info:
                break
            await asyncio.sleep(0.01)
        assert path_info is not None
        assert path_info[0].addrAddr == router_1_vmac.addrAddr

        # the node finds both routers
        i_ams = await node_app.who_is(992, 993, timeout=0.5)
        assert sorted(str(i_am.iAmDeviceIdentifier) for i_am in i_ams) == [
            "device,992",
            "device,993",
        ]
    finally:
        await close_apps(apps)


async def test_sample_direct(monkeypatch, samples, capsys):
    sc_direct = load_sample_module("sc-direct.py")
    direct_port = free_port()
    apps = []
    try:
        hub_app = sample_app(monkeypatch, *load_sample("sc-hub.json", samples))
        apps.append(hub_app)
        await asyncio.wait_for(sc_link_layer(hub_app).hub_function.listening.wait(), 5)

        # the accepting device listens on a free port instead of 4444
        objects, key = load_sample("sc-direct-a.json", samples)
        (port,) = [o for o in objects if o.get("network-type") == "secure-connect"]
        port["sc-direct-connect-binding"] = f"127.0.0.1:{direct_port}"
        port["sc-direct-connect-accept-uris"] = [f"wss://127.0.0.1:{direct_port}/"]
        app_a = sample_app(monkeypatch, objects, key)
        apps.append(app_a)
        app_b = sample_app(monkeypatch, *load_sample("sc-direct-b.json", samples))
        apps.append(app_b)
        for app in apps:
            await asyncio.wait_for(sc_link_layer(app).connector.connected.wait(), 5)
        switch_a, switch_b = sc_link_layer(app_a).switch, sc_link_layer(app_b).switch
        await asyncio.wait_for(switch_a.acceptor.listening.wait(), 5)

        # count the unicasts the hub forwards
        hub_function = sc_link_layer(hub_app).hub_function
        forwarded = []
        original = hub_function._forward

        async def _forward(source, header, data):
            forwarded.append(header.is_broadcast)
            await original(source, header, data)

        hub_function._forward = _forward

        await sc_direct.direct_to_peer(app_b, switch_b, 995)
        output = capsys.readouterr().out
        assert "through the hub: device,995 'SC-Direct-A'" in output
        assert "direct: device,995 'SC-Direct-A'" in output

        # Who-Is, I-Am, ReadProperty and its ACK, Address-Resolution and its
        # ACK, and nothing for the second ReadProperty
        assert forwarded == [True] + [False] * 5
        vmac_a = sc_link_layer(app_a).local_vmac.addrAddr
        assert switch_b.peer(SecureConnectAddress(vmac_a)) is not None

        # the network port properties on both sides
        port_b = app_b.get_object_id(ObjectIdentifier("network-port,1"))
        (entry,) = port_b.scDirectConnectConnectionStatus
        assert entry.uri == f"wss://127.0.0.1:{direct_port}/"
        assert entry.connectionState == SCConnectionState.connected
        port_a = app_a.get_object_id(ObjectIdentifier("network-port,1"))
        (entry,) = port_a.scDirectConnectConnectionStatus
        assert entry.uri == ""
        assert entry.peerVMAC == sc_link_layer(app_b).local_vmac.addrAddr
    finally:
        await close_apps(apps)


async def test_sample_failover(monkeypatch, samples):
    """The routers and the failover hub's own node move to the failover hub
    when the primary hub stops, and back when it starts again (Clause
    AB.5.2)."""
    sc_router = load_sample_module("sc-router.py")
    failover_port = free_port()

    def load(name):
        return load_sample(name, samples, failover_port)

    def start_primary():
        primary = sample_app(monkeypatch, *load("sc-hub.json"))
        apps.insert(0, primary)  # closed last
        return primary

    apps = []
    try:
        primary = start_primary()
        await asyncio.wait_for(sc_link_layer(primary).hub_function.listening.wait(), 5)
        failover = sample_app(monkeypatch, *load("sc-failover-hub.json"))
        apps.append(failover)
        failover_function = sc_link_layer(failover).hub_function
        await asyncio.wait_for(failover_function.listening.wait(), 5)

        routers = []
        for name in ("sc-router-1.json", "sc-router-2.json"):
            objects, key = load(name)
            sc_router.ipv4_port_address(
                sc_router.network_port(objects, "ipv4"),
                broadcast_ipv4_address(),
            )
            routers.append(sample_app(monkeypatch, objects, key))
        apps.extend(routers)

        # the nodes that fail over, retrying the primary hub quickly
        nodes = [failover] + routers
        for app in nodes:
            connector = sc_link_layer(app).connector
            await asyncio.wait_for(connector.connected.wait(), 5)
            connector.minimum_reconnect_time = 0.1
            connector.maximum_reconnect_time = 0.2

        def on(state):
            return all(
                app.get_object_id(
                    ObjectIdentifier("network-port,1")
                ).scHubConnectorState
                == state
                for app in nodes
            )

        assert on(SCHubConnectorState.connectedToPrimary)
        # the failover hub only has its own node, which is on the primary
        assert [c.vmac for c in failover_function.connections] == []

        # stop the primary hub, everyone moves to the failover hub
        apps.remove(primary)
        await close_apps([primary])
        await wait_for(lambda: on(SCHubConnectorState.connectedToFailover), 5)
        assert sorted(
            c.vmac.hex() for c in failover_function.connections if c.is_connected()
        ) == ["32b478429342", "524eb1cc9092", "628920a5dc6b"]

        # the routers reach each other through the failover hub
        i_ams = await routers[0].who_is(993, 993, timeout=0.5)
        assert [str(i_am.iAmDeviceIdentifier) for i_am in i_ams] == ["device,993"]

        # start the primary hub again, everyone moves back
        primary = start_primary()
        await wait_for(lambda: on(SCHubConnectorState.connectedToPrimary), 5)
        await wait_for(
            lambda: not any(c.is_connected() for c in failover_function.connections)
        )
        i_ams = await routers[1].who_is(992, 992, timeout=0.5)
        assert [str(i_am.iAmDeviceIdentifier) for i_am in i_ams] == ["device,992"]
    finally:
        await close_apps(apps)
