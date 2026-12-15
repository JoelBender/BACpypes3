"""
Test I-Am-Router-To-Network
---------------------------

A router announces itself on each port at start-up (Clause 6.6.2), and answers
Who-Is-Router-To-Network with I-Am-Router-To-Network, which is always sent with
a broadcast address (Clause 6.4.2) so every device on the network learns the
route from the one answer (see issue #223).

The start-up announcement is made by the Application once its link layers are
ready, see Application.ready(), so it isn't lost while sockets are being bound
or a BACnet/SC hub connection is being made.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy

from bacpypes3.app import Application
from bacpypes3.comm import Client, bind
from bacpypes3.debugging import ModuleLogger
from bacpypes3.local.device import DeviceObject
from bacpypes3.local.networkport import NetworkPortObject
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


class TrafficLog:
    """Network layer messages seen on the virtual networks."""

    def __init__(self, *names: str) -> None:
        self.log: list[tuple[str, Address, str, list, bool]] = []
        for name in names:
            network = VirtualNetwork(name)
            network.traffic_log = self.traffic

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


class Router(TrafficLog):
    """A router between net1/1 and net2/2, and a device on net1 that asks."""

    def __init__(self, suffix: str) -> None:
        super().__init__(f"net1-{suffix}", f"net2-{suffix}")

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

    async def ask(self, network=None):
        who = WhoIsRouterToNetwork(network)
        who.pduSource, who.pduDestination = ASKER, LocalBroadcast()
        await self.asker.request(who.encode())
        await asyncio.sleep(0.05)


def router_objects(suffix: str) -> list:
    """A device object and network ports on virtual networks 1 and 2."""
    objects = [
        DeviceObject(
            objectIdentifier=("device", 1),
            objectName="router",
            vendorIdentifier=999,
        )
    ]
    for net in (1, 2):
        objects.append(
            NetworkPortObject(
                objectIdentifier=("network-port", net),
                objectName=f"port-{net}",
                networkType="virtual",
                protocolLevel="bacnet-application",
                macAddress=ROUTER.addrAddr,
                networkInterfaceName=f"net{net}-{suffix}",
                networkNumber=net,
                networkNumberQuality="configured",
            )
        )
    return objects


async def test_startup_announcement():
    router = Router("startup")
    await router.nse.startup()
    await asyncio.sleep(0.05)

    assert sorted(router.i_am_router()) == [("net1", [2], True), ("net2", [1], True)]


async def test_startup_disabled():
    router = Router("disabled")
    NetworkServiceElement._startup_disabled = True
    try:
        await router.nse.startup()
    finally:
        NetworkServiceElement._startup_disabled = False
    await asyncio.sleep(0.05)

    assert router.i_am_router() == []


async def test_answer_is_broadcast():
    router = Router("specific")

    await router.ask(2)
    assert router.i_am_router() == [("net1", [2], True)]


async def test_answer_all_networks_is_broadcast():
    router = Router("all")

    await router.ask()
    assert router.i_am_router() == [("net1", [2], True)]


async def test_no_answer_for_network_behind_the_asker():
    router = Router("behind")

    await router.ask(1)
    assert router.i_am_router() == []


async def test_application_announces_when_ready():
    """The application announces the routes once its link layers are ready,
    and not before."""
    ready = asyncio.Event()

    class GatedApplication(Application):
        async def ready(self) -> None:
            await ready.wait()

    traffic = TrafficLog("net1-app", "net2-app")
    app = GatedApplication.from_object_list(router_objects("app"))
    try:
        await asyncio.sleep(0.05)
        assert traffic.i_am_router() == []

        ready.set()
        await asyncio.sleep(0.05)
        assert sorted(traffic.i_am_router()) == [
            ("net1", [2], True),
            ("net2", [1], True),
        ]
    finally:
        app.close()


async def test_application_not_ready():
    """When the link layers fail to become ready there is no announcement,
    the application learns about the error from its own ready() call."""

    class FailingApplication(Application):
        async def ready(self) -> None:
            raise OSError("no socket for you")

    traffic = TrafficLog("net1-fail", "net2-fail")
    app = FailingApplication.from_object_list(router_objects("fail"))
    try:
        await asyncio.sleep(0.05)
        assert app._startup_task.done()
        assert app._startup_task.exception() is None
        assert traffic.i_am_router() == []
    finally:
        app.close()


async def test_application_close_cancels_startup():
    """Closing the application before it is ready cancels the start-up."""

    class NeverReadyApplication(Application):
        async def ready(self) -> None:
            await asyncio.Event().wait()

    traffic = TrafficLog("net1-close", "net2-close")
    app = NeverReadyApplication.from_object_list(router_objects("close"))
    await asyncio.sleep(0)
    app.close()
    await asyncio.sleep(0.05)

    assert app._startup_task.cancelled()
    assert traffic.i_am_router() == []


async def test_application_startup_disabled():
    """Application._startup_disabled skips the start-up task entirely."""
    traffic = TrafficLog("net1-appdisabled", "net2-appdisabled")
    Application._startup_disabled = True
    try:
        app = Application.from_object_list(router_objects("appdisabled"))
    finally:
        Application._startup_disabled = False
    try:
        await asyncio.sleep(0.05)
        assert app._startup_task is None
        assert traffic.i_am_router() == []
    finally:
        app.close()
