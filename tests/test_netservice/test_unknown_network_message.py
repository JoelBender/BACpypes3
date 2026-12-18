#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Unknown Network Layer Messages
------------------------------

A network layer message whose type has no NPDU class, such as a reserved
type or a proprietary message from another vendor, is dropped rather than
raising RuntimeError (see issue #102).  Known message types still go up.
"""

from __future__ import annotations

from typing import List

import pytest

from bacpypes3.comm import Client, bind
from bacpypes3.debugging import ModuleLogger
from bacpypes3.netservice import NetworkAdapter
from bacpypes3.npdu import NPDU, NetworkCodec, WhoIsRouterToNetwork, npdu_types
from bacpypes3.pdu import PDU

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


@pytest.mark.parametrize("data", [RESERVED, PROPRIETARY])
async def test_network_adapter_drops_unknown(data):
    sap = ServiceAccessPoint()
    adapter = NetworkAdapter(sap)  # type: ignore[arg-type]

    await adapter.confirmation(PDU(data))
    assert sap.npdus == []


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
