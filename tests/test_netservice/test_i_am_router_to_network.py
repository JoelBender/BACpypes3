"""
Test I-Am-Router-To-Network
---------------------------

A router announces itself on each port at start-up (Clause 6.6.2), and answers
Who-Is-Router-To-Network with I-Am-Router-To-Network, which is always sent with
a broadcast address (Clause 6.4.2) so every device on the network learns the
route from the one answer (see issue #223).
"""

from __future__ import annotations

import asyncio
from copy import deepcopy

from bacpypes3.comm import Client, bind
from bacpypes3.debugging import ModuleLogger
from bacpypes3.netservice import NetworkServiceAccessPoint, NetworkServiceElement
from bacpypes3.npdu import NPDU, IAmRouterToNetwork, WhoIsRouterToNetwork, npdu_types
from bacpypes3.pdu import Address, LocalBroadcast, LocalStation
from bacpypes3.vlan import VirtualNetwork, VirtualNode
from bacpypes3.vlan.link import VirtualLinkLayer

# some debugging
_debug = 0
_log = ModuleLogger(globals())

ROUTER = LocalStation(b"\x01")
ASKER = LocalStation(b"\x0a")


class Sink(Client):
    async def confirmation(self, pdu):
        pass


class Router:
    """A router between net1/1 and net2/2, and a device on net1 that asks."""

    def __init__(self, suffix: str) -> None:
        self.log: list[tuple[str, Address, str, list, bool]] = []
        for name in (f"net1-{suffix}", f"net2-{suffix}"):
            network = VirtualNetwork(name)
            network.traffic_log = self.traffic

        self.nsap = NetworkServiceAccessPoint()
        self.nse = NetworkServiceElement()
        bind(self.nse, self.nsap)
        self.nsap.bind(
            VirtualLinkLayer(ROUTER, f"net1-{suffix}"), net=1, address=ROUTER
        )
        self.nsap.bind(
            VirtualLinkLayer(ROUTER, f"net2-{suffix}"), net=2, address=ROUTER
        )

        self.asker = Sink()
        bind(self.asker, VirtualNode(ASKER, f"net1-{suffix}"))

    def traffic(self, name, pdu):
        npdu = NPDU.decode(deepcopy(pdu))
        if npdu.npduNetMessage is None:
            return
        message = npdu_types[npdu.npduNetMessage].decode(npdu)
        networks = None
        if isinstance(message, IAmRouterToNetwork):
            networks = list(message.iartnNetworkList)
        broadcast = pdu.pduDestination.addrType == Address.localBroadcastAddr
        self.log.append(
            (
                name.split("-")[0],
                pdu.pduSource,
                type(message).__name__,
                networks,
                broadcast,
            )
        )

    def i_am_router(self):
        return [
            (net, networks, broadcast)
            for net, source, kind, networks, broadcast in self.log
            if source == ROUTER and kind == "IAmRouterToNetwork"
        ]

    async def ask(self, network=None):
        who = WhoIsRouterToNetwork(network)
        who.pduSource, who.pduDestination = ASKER, LocalBroadcast()
        await self.asker.request(who.encode())
        await asyncio.sleep(0.05)


async def test_startup_announcement():
    router = Router("startup")
    await asyncio.sleep(0.05)

    assert sorted(router.i_am_router()) == [("net1", [2], True), ("net2", [1], True)]


async def test_startup_disabled():
    NetworkServiceElement._startup_disabled = True
    try:
        router = Router("disabled")
    finally:
        NetworkServiceElement._startup_disabled = False
    await asyncio.sleep(0.05)

    assert router.i_am_router() == []


async def test_answer_is_broadcast():
    router = Router("specific")
    await asyncio.sleep(0.05)
    router.log.clear()

    await router.ask(2)
    assert router.i_am_router() == [("net1", [2], True)]


async def test_answer_all_networks_is_broadcast():
    router = Router("all")
    await asyncio.sleep(0.05)
    router.log.clear()

    await router.ask()
    assert router.i_am_router() == [("net1", [2], True)]


async def test_no_answer_for_network_behind_the_asker():
    router = Router("behind")
    await asyncio.sleep(0.05)
    router.log.clear()

    await router.ask(1)
    assert router.i_am_router() == []
