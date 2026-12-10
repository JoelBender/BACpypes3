#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
BBMD source checks (Annex J)
----------------------------

J.4.5: a BBMD only relays a *Forwarded-NPDU* that arrives from a peer
in its BDT, and only distributes a *Distribute-Broadcast-To-Network*
from a registered foreign device; any other sender gets a
Distribute-Broadcast-To-Network NAK (0x0060).  The IPv6 BBMD already
does both (see tests/test_ipv6/test_bbmd_annex_u.py).
"""

from typing import List, Tuple

import pytest

from bacpypes3.comm import Client, Server, bind
from bacpypes3.pdu import PDU, IPv4Address, LocalBroadcast
from bacpypes3.ipv4.bvll import (
    BVLLCodec,
    DistributeBroadcastToNetwork,
    ForwardedNPDU,
)
from bacpypes3.ipv4.service import BIPBBMD


class Sink(Server[PDU]):
    """Records every encoded frame the BBMD hands downstream."""

    def __init__(self) -> None:
        super().__init__()
        self.frames: List[Tuple[str, bytes]] = []

    async def indication(self, pdu: PDU) -> None:  # type: ignore[override]
        self.frames.append((str(pdu.pduDestination), bytes(pdu.pduData)))


class Upper(Client[PDU]):
    """Captures the PDUs the BBMD hands up to the network layer."""

    def __init__(self) -> None:
        super().__init__()
        self.pdus: List[PDU] = []

    async def confirmation(self, pdu: PDU) -> None:  # type: ignore[override]
        self.pdus.append(pdu)


LOCAL = IPv4Address("192.168.1.10/24")
PEER = IPv4Address("10.0.0.10/24")
FOREIGN = IPv4Address("172.16.0.5")
STRANGER = IPv4Address("203.0.113.66")
SPOOFED = IPv4Address("192.168.1.1")
NPDU = bytes.fromhex("01201000")


@pytest.fixture(params=[False, True], ids=["no-upper", "upper"])
async def bbmd_stack(request):
    """``[Upper] -> BIPBBMD -> BVLLCodec -> Sink`` with the FDT clock stopped."""
    bbmd = BIPBBMD(LOCAL)
    bbmd._fdt_clock_handle.cancel()
    bbmd.add_peer(LOCAL)
    bbmd.add_peer(PEER)
    bbmd.register_foreign_device(FOREIGN, 60)

    codec = BVLLCodec()
    sink = Sink()
    bind(bbmd, codec, sink)

    upper = None
    if request.param:
        upper = Upper()
        bind(upper, bbmd)

    try:
        yield bbmd, codec, sink, upper
    finally:
        bbmd._fdt_clock_handle.cancel()


async def test_forwarded_npdu_from_non_peer_is_dropped(bbmd_stack) -> None:
    _bbmd, codec, sink, upper = bbmd_stack

    msg = ForwardedNPDU(SPOOFED, NPDU, source=STRANGER, destination=LOCAL)
    await codec.confirmation(msg.encode())

    assert sink.frames == []
    if upper:
        assert upper.pdus == []


async def test_forwarded_npdu_from_peer_is_relayed(bbmd_stack) -> None:
    _bbmd, codec, sink, upper = bbmd_stack

    origin = IPv4Address("10.0.0.7")
    msg = ForwardedNPDU(origin, NPDU, source=PEER, destination=LOCAL)
    await codec.confirmation(msg.encode())

    assert [dest for dest, _ in sink.frames] == ["*", str(FOREIGN)]
    if upper:
        assert len(upper.pdus) == 1
        assert upper.pdus[0].pduSource == origin


async def test_distribute_from_unregistered_device_is_refused(bbmd_stack) -> None:
    _bbmd, codec, sink, upper = bbmd_stack

    msg = DistributeBroadcastToNetwork(NPDU, source=STRANGER, destination=LOCAL)
    await codec.confirmation(msg.encode())

    # only a Distribute-Broadcast-To-Network NAK back to the sender
    assert sink.frames == [(str(STRANGER), bytes.fromhex("810000060060"))]
    if upper:
        assert upper.pdus == []


async def test_distribute_from_registered_foreign_device(bbmd_stack) -> None:
    bbmd, codec, sink, upper = bbmd_stack
    other = IPv4Address("172.16.0.6")
    bbmd.register_foreign_device(other, 60)

    msg = DistributeBroadcastToNetwork(NPDU, source=FOREIGN, destination=LOCAL)
    await codec.confirmation(msg.encode())

    # local broadcast, the peer's directed broadcast, the other foreign
    # device, but not back to the sender
    assert [dest for dest, _ in sink.frames] == ["*", "10.0.0.255", str(other)]
    if upper:
        assert len(upper.pdus) == 1
        assert upper.pdus[0].pduSource == FOREIGN


async def test_forwarded_npdu_directed_broadcast_from_peer(bbmd_stack) -> None:
    """A peer using a directed broadcast reaches the foreign devices only."""
    _bbmd, codec, sink, upper = bbmd_stack

    msg = ForwardedNPDU(IPv4Address("10.0.0.7"), NPDU, source=PEER)
    msg.pduDestination = LocalBroadcast()
    await codec.confirmation(msg.encode())

    assert [dest for dest, _ in sink.frames] == [str(FOREIGN)]
    if upper:
        assert len(upper.pdus) == 1


async def test_forwarded_npdu_from_peer_address_on_other_port(bbmd_stack) -> None:
    """The BDT entry includes the port, a different port is not the peer."""
    _bbmd, codec, sink, upper = bbmd_stack

    msg = ForwardedNPDU(
        SPOOFED, NPDU, source=IPv4Address("10.0.0.10:47809"), destination=LOCAL
    )
    await codec.confirmation(msg.encode())

    assert sink.frames == []
    if upper:
        assert upper.pdus == []


async def test_forwarded_npdu_bbmd_not_in_own_bdt(bbmd_stack) -> None:
    """Without itself in the BDT the BBMD still accepts its peers but does
    not re-broadcast locally."""
    bbmd, codec, sink, upper = bbmd_stack
    bbmd.delete_peer(LOCAL)

    msg = ForwardedNPDU(IPv4Address("10.0.0.7"), NPDU, source=PEER, destination=LOCAL)
    await codec.confirmation(msg.encode())

    assert [dest for dest, _ in sink.frames] == [str(FOREIGN)]
    if upper:
        assert len(upper.pdus) == 1
