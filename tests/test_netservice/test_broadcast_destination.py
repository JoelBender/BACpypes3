"""
Test Broadcast Destination
--------------------------

The network layer passes the destination of an application layer message up
to the application, so the application can tell a broadcast from a message
sent to it, for example to ignore a confirmed request sent to a broadcast
address (135-2024 5.4.5.1 ConfirmedBroadcastReceived).

In a router the application is on one network (net1 here).  A message from
another network reaches it only with a DADR, a remote broadcast to net1 and a
global broadcast are still broadcasts when they come up.  A message without a
DADR that arrives on another network is not for the application.
"""

from __future__ import annotations

import asyncio

import pytest

from bacpypes3.comm import Client, bind
from bacpypes3.debugging import ModuleLogger
from bacpypes3.netservice import NetworkServiceAccessPoint, NetworkServiceElement
from bacpypes3.npdu import NPDU
from bacpypes3.pdu import (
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

ROUTER = LocalStation(b"\x01")
SENDER = LocalStation(b"\x0a")

# an unconfirmed Who-Is, the content does not matter to the network layer
APDU_DATA = b"\x10\x08"


class TApplication(Client):
    """Sits above the network layer and keeps what comes up."""

    def __init__(self) -> None:
        Client.__init__(self)
        self.received = []

    async def confirmation(self, pdu) -> None:
        self.received.append(pdu)


class Sender(Client):
    async def confirmation(self, pdu) -> None:
        pass


def make_router(suffix: str) -> TApplication:
    """A router between net1 and net2 with the application on net1."""
    VirtualNetwork(f"net1-{suffix}")
    VirtualNetwork(f"net2-{suffix}")

    nsap = NetworkServiceAccessPoint()
    nse = NetworkServiceElement()
    bind(nse, nsap)
    app = TApplication()
    bind(app, nsap)
    nsap.bind(VirtualLinkLayer(ROUTER, f"net1-{suffix}"), net=1, address=ROUTER)
    nsap.bind(VirtualLinkLayer(ROUTER, f"net2-{suffix}"), net=2, address=ROUTER)
    return app


async def send(
    suffix: str, net: int, destination: Address, dadr: Address | None = None
) -> None:
    """Send an application layer message from a device on the network."""
    sender = Sender()
    bind(sender, VirtualNode(SENDER, f"net{net}-{suffix}"))

    npdu = NPDU(APDU_DATA)
    npdu.pduSource = SENDER
    npdu.pduDestination = destination
    if dadr:
        npdu.npduDADR = dadr
        npdu.npduHopCount = 255
    await sender.request(npdu.encode())
    await asyncio.sleep(0.05)


@pytest.mark.parametrize(
    "name, net, destination, dadr, addr_type",
    [
        ("local", 1, LocalBroadcast(), None, Address.localBroadcastAddr),
        ("directed", 1, ROUTER, None, Address.localStationAddr),
        ("remote", 2, ROUTER, RemoteBroadcast(1), Address.localBroadcastAddr),
        (
            "remote-station",
            2,
            ROUTER,
            RemoteStation(1, ROUTER.addrAddr),
            Address.localStationAddr,
        ),
        (
            "global",
            2,
            LocalBroadcast(),
            GlobalBroadcast(),
            Address.globalBroadcastAddr,
        ),
    ],
)
async def test_destination(name, net, destination, dadr, addr_type):
    """The application sees whether the message was a broadcast."""
    suffix = f"dest-{name}"
    app = make_router(suffix)

    await send(suffix, net, destination, dadr)

    assert len(app.received) == 1
    pdu = app.received[0]
    assert pdu.pduDestination.addrType == addr_type
    assert pdu.pduData == APDU_DATA


@pytest.mark.parametrize(
    "destination", [LocalBroadcast(), ROUTER], ids=["broadcast", "directed"]
)
async def test_other_network_without_dadr(destination):
    """A message without a DADR on another network is not for the application."""
    suffix = f"other-{destination.addrType}"
    app = make_router(suffix)

    await send(suffix, 2, destination)

    assert not app.received
