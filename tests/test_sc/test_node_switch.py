#!/usr/bin/env python

"""
Test BACnet/SC Node Switch
--------------------------

Direct connections between nodes (Clause AB.4): address resolution through
the hub, the node switch sending unicasts through a direct connection and
everything else through the hub, and the initiating and accepting peers of
direct connections (Clauses AB.6.2.2 and AB.6.2.3), over real "wss"
connections using the throwaway PKI from conftest.py.
"""

import asyncio
import time
import uuid

import pytest
import websockets

from bacpypes3.basetypes import ErrorCode, SCConnectionState
from bacpypes3.comm import bind
from bacpypes3.debugging import ModuleLogger
from bacpypes3.pdu import (
    PDU,
    Address,
    LocalBroadcast,
    SecureConnectAddress,
    VirtualAddress,
)
from bacpypes3.sc.bvll import (
    AddressResolution,
    AddressResolutionACK,
    ConnectAccept,
    ConnectRequest,
    DisconnectACK,
    DisconnectRequest,
    EncapsulatedNPDU,
    Result,
)
from bacpypes3.sc.link import SCNodeLinkLayer
from bacpypes3.sc.service import DIRECT_CONNECT_SUBPROTOCOL, HUB_SUBPROTOCOL
from bacpypes3.sc.tls import create_ssl_context

from .test_hub_connector import decode, wait_for
from .test_hub_function import (  # noqa: F401 (the hub fixture)
    VMAC_A,
    VMAC_B,
    VMAC_C,
    RawNode,
    hub,
    node_context,
    npdu,
)
from .test_node_operation import Capture

# some debugging
_debug = 0
_log = ModuleLogger(globals())


def server_context(pki, name="node"):
    return create_ssl_context(
        pki[f"{name}.pem"], pki[f"{name}-key.pem"], pki["int.pem"], server_side=True
    )


class Node:
    """A node stack with a node switch, and the NPDUs it passes up."""

    def __init__(self, hub, pki, vmac, name="node", *, initiate=False, accept=False):
        self.vmac = SecureConnectAddress(vmac)
        self.device_uuid = uuid.uuid4()
        self.link_layer = SCNodeLinkLayer(
            self.vmac,
            self.device_uuid,
            hub.uri,
            ssl_context=node_context(pki, name),
            direct_connect_initiate=initiate,
            direct_connect_accept=accept,
            direct_connect_binding="127.0.0.1:0" if accept else None,
            server_ssl_context=server_context(pki, name) if accept else None,
            minimum_reconnect_time=2,
            connect_wait_timeout=5,
        )
        self.switch = self.link_layer.switch
        self.status = []
        if self.switch is not None:
            self.switch.on_status_change = lambda status, failed: self.status.append(
                (status, failed)
            )
        self.capture = Capture()
        bind(self.capture, self.link_layer)

    async def start(self):
        self.link_layer.start()
        await asyncio.wait_for(self.link_layer.connector.connected.wait(), 5)
        if (self.switch is not None) and (self.switch.acceptor is not None):
            await asyncio.wait_for(self.switch.acceptor.listening.wait(), 5)
            self.switch.accept_uris = [self.direct_uri]
        return self

    @property
    def direct_uri(self):
        port = self.switch.acceptor._server.sockets[0].getsockname()[1]
        return f"wss://127.0.0.1:{port}/"

    async def send(self, destination, data=b"\x01\x20"):
        await self.capture.request(PDU(data, destination=destination))

    async def close(self):
        await self.link_layer.close()


@pytest.fixture
def forwarded(hub):
    """Count the unicasts and broadcasts the hub function forwards."""
    counts = {"unicast": 0, "broadcast": 0}
    original = hub._forward

    async def _forward(source, header, data):
        counts["broadcast" if header.is_broadcast else "unicast"] += 1
        await original(source, header, data)

    hub._forward = _forward
    return counts


@pytest.fixture
async def nodes(hub, pki):
    """Node A accepts direct connections, node B initiates them."""
    a = await Node(hub, pki, VMAC_A, accept=True).start()
    b = await Node(hub, pki, VMAC_B, "node2", initiate=True).start()
    yield a, b
    await b.close()
    await a.close()


def entry(node, uri=None):
    """The latest SC_Direct_Connect_Connection_Status entry."""
    (status, _) = node.status[-1]
    if uri is not None:
        (found,) = [e for e in status if e.uri == uri]
        return found
    (found,) = status
    return found


#
#   Address resolution (Clauses AB.3.3 and AB.4.1)
#


async def test_address_resolution(nodes):
    a, b = nodes
    assert await b.switch.resolve(a.vmac) == [a.direct_uri]


async def test_address_resolution_not_accepted(hub, pki, nodes):
    a, b = nodes
    # B does not accept direct connections, so it NAKs
    with pytest.raises(RuntimeError, match="optional"):
        await a.link_layer.connector.address_resolution(b.vmac)


async def test_address_resolution_no_switch(hub, pki):
    plain = await Node(hub, pki, VMAC_C).start()
    b = await Node(hub, pki, VMAC_B, "node2", initiate=True).start()
    try:
        with pytest.raises(RuntimeError):
            await b.switch.resolve(plain.vmac)
        assert await b.switch.connect(plain.vmac) is False
    finally:
        await b.close()
        await plain.close()


#
#   Direct connections (Clause AB.4.2)
#


async def test_unicast_through_direct_connection(nodes, forwarded):
    a, b = nodes
    assert await b.switch.connect(a.vmac) is True
    await wait_for(lambda: a.switch.peer(b.vmac) is not None)
    # the Address-Resolution and its ACK went through the hub
    assert forwarded["unicast"] == 2
    forwarded["unicast"] = 0

    # B to A goes through the direct connection, the originating node is
    # the connection peer
    await b.send(Address(VMAC_A), b"\x01\x20")
    await wait_for(lambda: a.capture.received)
    (pdu,) = a.capture.received
    assert pdu.pduSource.addrAddr == VMAC_B
    assert pdu.pduDestination.addrAddr == VMAC_A
    assert pdu.pduData == b"\x01\x20"

    # A answers through the same connection, it is used both ways
    await a.send(Address(VMAC_B), b"\x01\x00")
    await wait_for(lambda: b.capture.received)
    assert b.capture.received[0].pduSource.addrAddr == VMAC_A
    assert forwarded["unicast"] == 0


async def test_broadcast_through_hub(nodes, forwarded):
    a, b = nodes
    assert await b.switch.connect(a.vmac)

    # broadcasts always go to the hub (Clause AB.1.6)
    await b.send(LocalBroadcast(), b"\x01\x00")
    await wait_for(lambda: a.capture.received)
    assert forwarded["broadcast"] == 1


async def test_disconnect_falls_back_to_hub(nodes, forwarded):
    a, b = nodes
    assert await b.switch.connect(a.vmac)
    await b.switch.disconnect(a.vmac)
    await wait_for(lambda: a.switch.peer(b.vmac) is None)
    assert b.switch.peer(a.vmac) is None
    forwarded["unicast"] = 0

    await b.send(Address(VMAC_A))
    await wait_for(lambda: a.capture.received)
    assert forwarded["unicast"] == 1


async def test_connection_status(nodes):
    a, b = nodes
    assert await b.switch.connect(a.vmac)
    await wait_for(lambda: a.status)

    # the initiated entry has the URI, the accepted one an empty string
    initiated = entry(b, a.direct_uri)
    assert initiated.connectionState == SCConnectionState.connected
    assert initiated.peerVMAC == VMAC_A
    assert initiated.peerUUID == a.device_uuid.bytes
    accepted = entry(a)
    assert accepted.uri == ""
    assert accepted.connectionState == SCConnectionState.connected
    assert accepted.peerVMAC == VMAC_B
    assert accepted.peerUUID == b.device_uuid.bytes

    await b.switch.disconnect(a.vmac)
    await wait_for(lambda: entry(a).connectionState == SCConnectionState.notConnected)
    assert entry(b, a.direct_uri).connectionState == SCConnectionState.notConnected


async def test_connect_failed(nodes):
    _, b = nodes
    uri = "wss://127.0.0.1:1/"
    assert await b.switch.connect(SecureConnectAddress(VMAC_C), [uri]) is False
    failed = entry(b, uri)
    assert failed.connectionState == SCConnectionState.failedToConnect
    assert failed.error.errorCode == ErrorCode.tcpConnectionRefused


async def test_reconnect_timeout(nodes):
    """Attempts to the same node are at least the minimum reconnect time
    apart (Clause AB.4)."""
    _, b = nodes
    b.link_layer.connector.minimum_reconnect_time = 0.3
    vmac = SecureConnectAddress(VMAC_C)
    await b.switch.connect(vmac, ["wss://127.0.0.1:1/"])
    start = time.monotonic()
    await b.switch.connect(vmac, ["wss://127.0.0.1:1/"])
    assert time.monotonic() - start >= 0.25


async def test_initiate_not_enabled(nodes):
    a, b = nodes
    with pytest.raises(RuntimeError):
        await a.switch.connect(b.vmac)


async def test_close_disconnects(nodes):
    a, b = nodes
    assert await b.switch.connect(a.vmac)
    await b.switch.close()
    await wait_for(lambda: a.switch.peer(b.vmac) is None)
    assert b.switch.initiated == []


#
#   The accepting peer (Clause AB.6.2.3)
#


class RawDirect(RawNode):
    """A direct connection made by hand."""

    async def open(
        self, node, pki, name="node2", subprotocol=DIRECT_CONNECT_SUBPROTOCOL
    ):
        self.ws = await websockets.connect(
            node.direct_uri,
            ssl=node_context(pki, name),
            subprotocols=[websockets.Subprotocol(subprotocol)],
            ping_interval=None,
        )
        return self


async def test_direct_subprotocol_required(nodes, pki):
    a, _ = nodes
    with pytest.raises(websockets.exceptions.InvalidStatus):
        await RawDirect(VMAC_C).open(a, pki, subprotocol=HUB_SUBPROTOCOL)


async def test_accepting_peer_local_vmac_collision(nodes, pki):
    """The local BVLL entity is a connection peer of the node switch
    (Clause AB.6.2.1)."""
    a, _ = nodes
    raw = RawDirect(VMAC_A)
    nak = await raw.connect(a, pki)
    assert isinstance(nak, Result)
    assert nak.error_code == ErrorCode.nodeDuplicateVmac
    await raw.ws.wait_closed()
    (_, failed) = a.status[-1]
    assert failed[0].error.errorCode == ErrorCode.nodeDuplicateVmac


async def test_accepting_peer_connect_accept(nodes, pki):
    a, _ = nodes
    raw = RawDirect(VMAC_C)
    accept = await raw.connect(a, pki)
    # the VMAC and Device UUID of the accepting node (Clause AB.2.11)
    assert isinstance(accept, ConnectAccept)
    assert accept.vmac_address.addrAddr == VMAC_A
    assert accept.device_uuid == a.device_uuid

    # an NPDU without addresses is for this node, from the connection peer
    lpdu = npdu(VMAC_A)
    lpdu.bvlcDestinationVirtualAddress = None
    await raw.send(lpdu)
    await wait_for(lambda: a.capture.received)
    assert a.capture.received[0].pduSource.addrAddr == VMAC_C

    # Address-Resolution through the direct connection is answered too
    request = AddressResolution()
    request.bvlcMessageID = 0x0303
    await raw.send(request)
    ack = await raw.recv()
    assert isinstance(ack, AddressResolutionACK)
    assert ack.bvlcMessageID == 0x0303
    assert ack.websocket_uris == a.direct_uri
    await raw.close()


async def test_accepting_peer_discards_broadcast(nodes, pki):
    """A broadcast from a direct connection is discarded (Clause AB.4.2.2)."""
    a, _ = nodes
    raw = RawDirect(VMAC_C)
    assert isinstance(await raw.connect(a, pki), ConnectAccept)
    await raw.send(npdu(SecureConnectAddress.local_broadcast))
    lpdu = npdu(VMAC_B)  # for another node
    await raw.send(lpdu)
    await asyncio.sleep(0.1)
    assert a.capture.received == []
    await raw.close()


def direct_npdu(payload=b"\x01\x20", message_id=0x0606):
    """An NPDU without VMACs, as on a direct connection (Clause AB.4.2)."""
    lpdu = EncapsulatedNPDU(payload)
    lpdu.bvlcMessageID = message_id
    return lpdu


def spoofed_npdu(origin, message_id=0x0505):
    """An NPDU that claims to come from another node."""
    lpdu = direct_npdu(message_id=message_id)
    lpdu.bvlcOriginatingVirtualAddress = VirtualAddress(origin)
    return lpdu


def assert_origin_nak(nak, message_id=0x0505):
    """The NAK of a message with an originating VMAC on a direct connection,
    it goes back on the connection without VMACs (Clauses AB.3.1.5 and
    AB.4.2.2)."""
    assert isinstance(nak, Result)
    assert nak.result_code == 0x01
    assert nak.result_function == EncapsulatedNPDU.bvlcFunction
    assert nak.bvlcMessageID == message_id
    assert nak.error_code == ErrorCode.parameterOutOfRange
    assert nak.bvlcOriginatingVirtualAddress is None
    assert nak.bvlcDestinationVirtualAddress is None


async def test_accepting_peer_rejects_originating_vmac(nodes, pki):
    """The connection peer is the only node a message on a direct connection
    comes from, one that names an originating node is rejected, whether
    it is the peer itself or another node (Clause AB.4.2.2)."""
    a, _ = nodes
    raw = RawDirect(VMAC_C)
    assert isinstance(await raw.connect(a, pki), ConnectAccept)

    for origin in (VMAC_B, VMAC_C):
        await raw.send(spoofed_npdu(origin))
        assert_origin_nak(await raw.recv())

    # with a destination too
    lpdu = spoofed_npdu(VMAC_B)
    lpdu.bvlcDestinationVirtualAddress = VirtualAddress(VMAC_A)
    await raw.send(lpdu)
    assert_origin_nak(await raw.recv())

    # still connected, and the same NPDU without the VMAC is accepted
    await raw.send(direct_npdu())
    await wait_for(lambda: a.capture.received)
    (pdu,) = a.capture.received
    assert pdu.pduSource.addrAddr == VMAC_C
    await raw.close()


async def test_initiating_peer_rejects_originating_vmac(nodes, pki):
    """The initiating peer of a direct connection rejects a message that
    names an originating node too (Clause AB.4.2.2)."""
    _, b = nodes
    naks = asyncio.Queue()

    # an accepting peer that claims its NPDU comes from node A
    async def handler(ws):
        request = decode(await ws.recv())
        assert isinstance(request, ConnectRequest)
        accept = ConnectAccept(
            vmac_address=VirtualAddress(VMAC_C),
            device_uuid=uuid.uuid4(),
            maximum_bvlc_length=1497,
            maximum_npdu_length=1476,
        )
        accept.bvlcMessageID = request.bvlcMessageID
        await ws.send(bytes(accept.encode().pduData))
        await ws.send(bytes(spoofed_npdu(VMAC_A).encode().pduData))
        naks.put_nowait(decode(await ws.recv()))
        await ws.send(bytes(direct_npdu(b"\x01\x00").encode().pduData))
        await ws.wait_closed()

    server = await websockets.serve(
        handler,
        "127.0.0.1",
        0,
        ssl=server_context(pki),
        subprotocols=[websockets.Subprotocol(DIRECT_CONNECT_SUBPROTOCOL)],
    )
    try:
        port = server.sockets[0].getsockname()[1]
        assert await b.switch.connect(
            SecureConnectAddress(VMAC_C), [f"wss://127.0.0.1:{port}/"]
        )
        assert_origin_nak(await asyncio.wait_for(naks.get(), 5))

        # only the NPDU without an originating VMAC went up, from the peer
        await wait_for(lambda: b.capture.received)
        (pdu,) = b.capture.received
        assert pdu.pduSource.addrAddr == VMAC_C
        assert pdu.pduData == b"\x01\x00"
        await b.switch.disconnect(SecureConnectAddress(VMAC_C))
    finally:
        server.close()
        await server.wait_closed()


async def test_accepting_peer_known_uuid(nodes, pki):
    a, _ = nodes
    first = RawDirect(VMAC_C)
    assert isinstance(await first.connect(a, pki), ConnectAccept)
    await wait_for(lambda: first.device_uuid.bytes in a.switch.by_uuid)
    original = a.switch.by_uuid[first.device_uuid.bytes]

    # the same device again replaces the connection
    second = RawDirect(VMAC_C, first.device_uuid)
    assert isinstance(await second.connect(a, pki), ConnectAccept)
    request = await first.recv()
    assert isinstance(request, DisconnectRequest)
    ack = DisconnectACK()
    ack.bvlcMessageID = request.bvlcMessageID
    await first.send(ack)
    await first.ws.wait_closed()

    await wait_for(lambda: a.switch.by_uuid.get(first.device_uuid.bytes))
    replacement = a.switch.by_uuid[first.device_uuid.bytes]
    assert replacement is not original
    assert replacement.is_connected()
    assert entry(a).connectionState == SCConnectionState.connected
    await second.close()


async def test_initiating_peer_duplicate_vmac(nodes, pki):
    """A NODE_DUPLICATE_VMAC NAK of a direct Connect-Request makes the node
    choose a new VMAC (Clause AB.6.2.2)."""
    _, b = nodes
    old = b.link_layer.local_vmac.addrAddr

    # an accepting peer that says B's VMAC is in use
    async def handler(ws):
        request = decode(await ws.recv())
        assert isinstance(request, ConnectRequest)
        nak = Result(
            result_function=request.bvlcFunction,
            result_code=0x01,
            error_class=7,
            error_code=ErrorCode.nodeDuplicateVmac,
        )
        nak.bvlcMessageID = request.bvlcMessageID
        await ws.send(bytes(nak.encode().pduData))
        await ws.wait_closed()

    server = await websockets.serve(
        handler,
        "127.0.0.1",
        0,
        ssl=server_context(pki),
        subprotocols=[websockets.Subprotocol(DIRECT_CONNECT_SUBPROTOCOL)],
    )
    try:
        port = server.sockets[0].getsockname()[1]
        assert not await b.switch.connect(
            SecureConnectAddress(VMAC_C), [f"wss://127.0.0.1:{port}/"]
        )
        await wait_for(lambda: b.link_layer.local_vmac.addrAddr != old, timeout=5)
        await asyncio.wait_for(b.link_layer.connector.connected.wait(), 15)
    finally:
        server.close()
        await server.wait_closed()
