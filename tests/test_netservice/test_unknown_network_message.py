#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Unknown Network Layer Messages
------------------------------

A network layer message whose type has no NPDU class, such as a reserved
type or a proprietary message from another vendor, doesn't raise RuntimeError
(see issue #102).  NetworkCodec drops it, NetworkAdapter passes it up as an
NPDU so the network service access point can deal with it.  Known message
types still go up decoded.

A router relays an unknown message type to its destination network like any
other NPDU (Clause 6.6.3.1), and answers one sent to it with a
Reject-Message-To-Network with reason 3 (Clause 6.6.3.5).  Broadcasts aren't
answered, and a device that isn't a router doesn't answer.
"""

from __future__ import annotations

import asyncio
from typing import List, Optional

import pytest

from bacpypes3.comm import Client, bind
from bacpypes3.debugging import ModuleLogger
from bacpypes3.netservice import (
    NetworkAdapter,
    NetworkServiceAccessPoint,
    NetworkServiceElement,
)
from bacpypes3.npdu import (
    NPDU,
    NetworkCodec,
    RejectMessageToNetwork,
    WhoIsRouterToNetwork,
    npdu_types,
)
from bacpypes3.pdu import (
    PDU,
    Address,
    GlobalBroadcast,
    LocalBroadcast,
    LocalStation,
    RemoteBroadcast,
    RemoteStation,
)
from bacpypes3.vlan import VirtualNetwork, VirtualNode
from bacpypes3.vlan.link import VirtualLinkLayer

# some debugging
_debug = 0
_log = ModuleLogger(globals())

# version 1, network layer message, then the message type
RESERVED = bytes.fromhex("01807f")  # 0x7F, reserved for use by ASHRAE
PROPRIETARY = bytes.fromhex("0180800123")  # 0x80, vendor 291
WHO_IS_ROUTER = bytes.fromhex("018000")  # Who-Is-Router-To-Network


class ServiceAccessPoint:
    """Just enough of a network service access point for an adapter."""

    def __init__(self) -> None:
        self.npdus: List[NPDU] = []

    async def process_npdu(self, adapter: NetworkAdapter, npdu: NPDU) -> None:
        self.npdus.append(npdu)


class Upper(Client[NPDU]):
    """Collects what a NetworkCodec sends up."""

    def __init__(self) -> None:
        super().__init__()
        self.npdus: List[NPDU] = []

    async def confirmation(self, npdu: NPDU) -> None:
        self.npdus.append(npdu)


def test_message_types_are_unknown():
    assert 0x7F not in npdu_types
    assert 0x80 not in npdu_types


@pytest.mark.parametrize(
    "data, message_type, vendor_id", [(RESERVED, 0x7F, None), (PROPRIETARY, 0x80, 291)]
)
async def test_network_adapter_passes_unknown(data, message_type, vendor_id):
    sap = ServiceAccessPoint()
    adapter = NetworkAdapter(sap)  # type: ignore[arg-type]

    await adapter.confirmation(PDU(data))
    assert len(sap.npdus) == 1
    npdu = sap.npdus[0]
    assert type(npdu) is NPDU
    assert npdu.npduNetMessage == message_type
    if vendor_id is not None:
        assert npdu.npduVendorID == vendor_id


async def test_network_adapter_passes_known():
    sap = ServiceAccessPoint()
    adapter = NetworkAdapter(sap)  # type: ignore[arg-type]

    await adapter.confirmation(PDU(WHO_IS_ROUTER))
    assert len(sap.npdus) == 1
    assert isinstance(sap.npdus[0], WhoIsRouterToNetwork)


@pytest.mark.parametrize("data", [RESERVED, PROPRIETARY])
async def test_network_codec_drops_unknown(data):
    upper = Upper()
    codec = NetworkCodec()
    bind(upper, codec)

    await codec.confirmation(PDU(data))
    assert upper.npdus == []


async def test_network_codec_passes_known():
    upper = Upper()
    codec = NetworkCodec()
    bind(upper, codec)

    await codec.confirmation(PDU(WHO_IS_ROUTER))
    assert len(upper.npdus) == 1
    assert isinstance(upper.npdus[0], WhoIsRouterToNetwork)


#
#   A router between net1 and net2
#

ROUTER = LocalStation(b"\x01")
SENDER = LocalStation(b"\x0a")
DEST = LocalStation(b"\x0b")

# a proprietary message type from vendor 291, and its content
MESSAGE_TYPE = 0x80
VENDOR_ID = 291
CONTENT = b"\x12\x34"


class Node(Client):
    """A device on a network that keeps the NPDUs it receives."""

    def __init__(self, address: Address, network: str) -> None:
        Client.__init__(self)
        self.received: List[NPDU] = []
        bind(self, VirtualNode(address, network))

    async def confirmation(self, pdu) -> None:
        npdu = NPDU.decode(pdu)
        if npdu.npduNetMessage == RejectMessageToNetwork.pduType:
            reject = RejectMessageToNetwork.decode(npdu)
            reject.update(npdu)
            npdu = reject
        self.received.append(npdu)

    async def send_unknown(
        self,
        destination: Address,
        dadr: Optional[Address] = None,
        sadr: Optional[Address] = None,
        message_type: int = MESSAGE_TYPE,
    ) -> None:
        npdu = NPDU(CONTENT)
        npdu.pduDestination = destination
        npdu.npduNetMessage = message_type
        npdu.npduVendorID = VENDOR_ID
        if dadr:
            npdu.npduDADR = dadr
            npdu.npduHopCount = 255
        if sadr:
            npdu.npduSADR = sadr
        await self.request(npdu.encode())
        await asyncio.sleep(0.05)


def make_network(suffix: str, router: bool = True):
    """A router between net1 and net2, or just a device on net1, with a
    sender on net1 and another device on net2."""
    VirtualNetwork(f"net1-{suffix}")
    VirtualNetwork(f"net2-{suffix}")

    nsap = NetworkServiceAccessPoint()
    nse = NetworkServiceElement()
    bind(nse, nsap)
    nsap.bind(VirtualLinkLayer(ROUTER, f"net1-{suffix}"), net=1, address=ROUTER)
    if router:
        nsap.bind(VirtualLinkLayer(ROUTER, f"net2-{suffix}"), net=2, address=ROUTER)

    return Node(SENDER, f"net1-{suffix}"), Node(DEST, f"net2-{suffix}")


def check_relayed(npdu: NPDU, message_type: int = MESSAGE_TYPE) -> None:
    assert npdu.npduNetMessage == message_type
    if message_type >= 0x80:
        assert npdu.npduVendorID == VENDOR_ID
    assert npdu.pduData == CONTENT
    assert npdu.npduSADR == RemoteStation(1, SENDER.addrAddr)


@pytest.mark.parametrize("message_type", [MESSAGE_TYPE, 0x7F])
async def test_relayed_to_station(message_type):
    sender, dest = make_network(f"station-{message_type}")
    await sender.send_unknown(
        ROUTER, dadr=RemoteStation(2, DEST.addrAddr), message_type=message_type
    )

    assert len(dest.received) == 1
    npdu = dest.received[0]
    check_relayed(npdu, message_type)
    assert npdu.pduDestination == DEST
    assert npdu.npduDADR is None
    assert sender.received == []


async def test_relayed_remote_broadcast():
    sender, dest = make_network("remote-broadcast")
    await sender.send_unknown(ROUTER, dadr=RemoteBroadcast(2))

    assert len(dest.received) == 1
    check_relayed(dest.received[0])
    assert dest.received[0].pduDestination.addrType == Address.localBroadcastAddr
    assert sender.received == []


async def test_relayed_global_broadcast():
    """Relayed, and not answered, a broadcast isn't sent to the router."""
    sender, dest = make_network("global-broadcast")
    await sender.send_unknown(LocalBroadcast(), dadr=GlobalBroadcast())

    assert len(dest.received) == 1
    check_relayed(dest.received[0])
    assert sender.received == []


def check_rejected(node: Node, dnet: int) -> RejectMessageToNetwork:
    assert len(node.received) == 1
    reject = node.received[0]
    assert isinstance(reject, RejectMessageToNetwork)
    assert reject.rmtnRejectionReason == 3
    assert reject.rmtnDNET == dnet
    return reject


@pytest.mark.parametrize("message_type", [MESSAGE_TYPE, 0x7F])
async def test_sent_to_router_is_rejected(message_type):
    sender, dest = make_network(f"rejected-{message_type}")
    await sender.send_unknown(ROUTER, message_type=message_type)

    reject = check_rejected(sender, 1)
    assert reject.npduDADR is None
    assert dest.received == []


async def test_sent_to_router_by_network_number():
    """A DADR with the router's address on net1, sent from net2."""
    sender, dest = make_network("rejected-dadr")
    await dest.send_unknown(ROUTER, dadr=RemoteStation(1, ROUTER.addrAddr))

    check_rejected(dest, 1)
    assert sender.received == []


async def test_rejected_back_through_a_router():
    """A message from another network is answered through the router it
    came from."""
    sender, dest = make_network("rejected-routed")
    origin = RemoteStation(5, b"\x33")
    await sender.send_unknown(ROUTER, sadr=origin)

    reject = check_rejected(sender, 1)
    assert reject.npduDADR == origin


async def test_local_broadcast_not_answered():
    sender, dest = make_network("local-broadcast")
    await sender.send_unknown(LocalBroadcast())

    assert sender.received == []
    assert dest.received == []


async def test_not_a_router():
    """A device with one network doesn't answer."""
    sender, dest = make_network("not-a-router", router=False)
    await sender.send_unknown(ROUTER)

    assert sender.received == []
