#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Foreign device broadcasts while registering (IPv6)
--------------------------------------------------

A broadcast sent while the BBMD registration is still in process waits for the
registration response, and is dropped if the response doesn't arrive in time.
"""

import asyncio

import pytest

from bacpypes3.comm import Server, bind
from bacpypes3.ipv6 import service
from bacpypes3.ipv6.bvll import LPDU, DistributeBroadcastToNetwork
from bacpypes3.pdu import IPv6Address, LocalBroadcast, PDU, VirtualAddress


class Sink(Server[LPDU]):
    def __init__(self) -> None:
        super().__init__()
        self.pdus = []

    async def indication(self, pdu: LPDU) -> None:
        self.pdus.append(pdu)


@pytest.fixture
async def foreign_device():
    foreign = service.BIPForeign(
        virtual_address=VirtualAddress(bytes.fromhex("010203"))
    )
    foreign.bbmdAddress = IPv6Address("[fd77:3:b::10]")
    foreign.bbmdRegistrationStatus = -1
    sink = Sink()
    bind(foreign, sink)
    return foreign, sink


async def test_broadcast_waits_for_registration(foreign_device):
    foreign, sink = foreign_device

    task = asyncio.ensure_future(
        foreign.indication(PDU(b"xyz", destination=LocalBroadcast()))
    )
    await asyncio.sleep(0.01)
    assert not task.done()

    foreign.bbmdRegistrationStatus = 0
    foreign._registration_event.set()
    await task

    assert len(sink.pdus) == 1
    assert isinstance(sink.pdus[0], DistributeBroadcastToNetwork)
    assert sink.pdus[0].pduDestination == foreign.bbmdAddress


async def test_broadcast_dropped_without_registration(foreign_device, monkeypatch):
    foreign, sink = foreign_device
    monkeypatch.setattr(service, "REGISTRATION_TIMEOUT", 0.01)

    await foreign.indication(PDU(b"xyz", destination=LocalBroadcast()))

    assert sink.pdus == []
