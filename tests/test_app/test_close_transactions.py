"""
Test Close Transactions
-----------------------

Application.close() aborts the transactions that are still running, so nothing
is sent through link layers that are closed and no request is left without a
result.  Retries that can't be sent count like the others, so a request also
ends when the link layer stops working without being closed (see issue #257).
"""

from __future__ import annotations

import asyncio

import pytest

from bacpypes3.apdu import (
    AbortPDU,
    AbortReason,
    ReadPropertyRequest,
    WritePropertyRequest,
)
from bacpypes3.app import Application, DeviceInfoCache
from bacpypes3.appservice import ApplicationServiceAccessPoint
from bacpypes3.basetypes import Segmentation
from bacpypes3.comm import Server, bind
from bacpypes3.constructeddata import Any
from bacpypes3.debugging import ModuleLogger
from bacpypes3.ipv4.app import BBMDApplication, ForeignApplication, NormalApplication
from bacpypes3.local.device import DeviceObject
from bacpypes3.pdu import Address, IPv4Address
from bacpypes3.primitivedata import OctetString

# some debugging
_debug = 0
_log = ModuleLogger(globals())

PEER = Address("192.168.0.10")
TIMEOUT_MS = 3000
RETRIES = 3

# long enough for every retry and timeout
ALL_RETRIES = TIMEOUT_MS / 1000 * (RETRIES + 2)


class SilentLink(Server):
    """Counts what is sent and never answers.  Nothing goes out while the link
    is not ready, and a broken one raises an error instead."""

    def __init__(self) -> None:
        super().__init__()
        self.ready = asyncio.Event()
        self.ready.set()
        self.broken = False
        self.sent = 0

    async def indication(self, pdu):
        await self.ready.wait()
        if self.broken:
            raise OSError("network is down")
        self.sent += 1


class SlowApplication(Application):
    """Never answers a request."""

    async def do_ReadPropertyRequest(self, apdu):
        pass


def make_application():
    app = SlowApplication()
    app.asap = ApplicationServiceAccessPoint(device_info_cache=DeviceInfoCache())
    app.asap.apduTimeout = TIMEOUT_MS
    app.asap.numberOfApduRetries = RETRIES
    link = SilentLink()
    bind(app, app.asap, link)
    return app, link


def read_request(**kwargs) -> ReadPropertyRequest:
    return ReadPropertyRequest(
        objectIdentifier=("analogValue", 1),
        propertyIdentifier="presentValue",
        **kwargs,
    )


def check_aborted(future) -> None:
    assert future.done()
    err = future.exception()
    assert isinstance(err, AbortPDU)
    assert err.apduAbortRejectReason == AbortReason.other


async def test_outstanding_request(clocked_test):
    """The request is aborted and there are no more retries."""
    app, link = make_application()
    future = app.request(read_request(destination=PEER))
    await clocked_test.advance(TIMEOUT_MS / 1000 * 1.5)
    assert link.sent == 2

    app.close()
    check_aborted(future)
    assert not app.asap.clientTransactions

    await clocked_test.advance(ALL_RETRIES)
    assert link.sent == 2
    assert not app._requests


async def test_canceled_request(clocked_test):
    """Canceling the future doesn't end the transaction, closing does."""
    app, link = make_application()
    future = app.request(read_request(destination=PEER))
    await clocked_test.advance(0)
    future.cancel()
    await clocked_test.advance(0)

    app.close()
    assert not app.asap.clientTransactions

    await clocked_test.advance(ALL_RETRIES)
    assert link.sent == 1


async def test_request_not_started(clocked_test):
    """Close before the task that sends the request gets to run."""
    app, link = make_application()
    future = app.request(read_request(destination=PEER))

    app.close()
    check_aborted(future)

    await clocked_test.advance(ALL_RETRIES)
    assert link.sent == 0
    assert not app.asap.clientTransactions


async def test_request_waiting_for_link(clocked_test):
    """Close while the request is waiting for the link layer."""
    app, link = make_application()
    link.ready.clear()
    future = app.request(read_request(destination=PEER))
    await clocked_test.advance(0)

    app.close()
    check_aborted(future)

    link.ready.set()
    await clocked_test.advance(ALL_RETRIES)
    assert link.sent == 0


async def test_unanswered_indication(clocked_test):
    """The client isn't sent an abort when the application is closed before
    it answers a request."""
    app, link = make_application()
    apdu = read_request().encode()
    apdu.pduSource = PEER
    apdu.apduInvokeID = 1
    apdu.apduSeg = apdu.apduMor = apdu.apduSA = False
    apdu.apduMaxSegs = 0
    apdu.apduMaxResp = 5
    await link.response(apdu.encode())
    assert len(app.asap.serverTransactions) == 1

    app.close()
    assert not app.asap.serverTransactions

    await clocked_test.advance(ALL_RETRIES)
    assert link.sent == 0


def test_loop_not_running():
    """Close after the event loop stopped, a segment has been sent again."""
    app = future = None

    async def send_segment_again():
        nonlocal app, future
        app, link = make_application()
        app.asap.segmentationSupported = Segmentation.segmentedBoth
        app.asap.segmentTimeout = 10
        future = app.request(
            WritePropertyRequest(
                objectIdentifier=("analogValue", 1),
                propertyIdentifier="description",
                propertyValue=Any(OctetString(bytes(3000))),
                destination=PEER,
            )
        )
        while link.sent < 2:
            await asyncio.sleep(0.001)

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(send_segment_again())
        app.close()
        check_aborted(future)
        assert not app.asap.clientTransactions
    finally:
        loop.close()


@pytest.mark.parametrize(
    "application_class", [NormalApplication, ForeignApplication, BBMDApplication]
)
async def test_ipv4_applications(application_class):
    """The applications that build their own link layer."""
    device = DeviceObject(objectIdentifier=("device", 999), objectName="dut")
    app = application_class(device, IPv4Address("127.0.0.1/32:0"))
    future = app.request(read_request(destination=PEER))
    await asyncio.sleep(0)
    assert len(app.asap.clientTransactions) == 1

    app.close()
    check_aborted(future)
    assert not app.asap.clientTransactions


@pytest.mark.parametrize("broken", [False, True])
async def test_retries_not_sent(clocked_test, broken):
    """A retry counts when it has to wait for the link layer or the send
    fails, so the request still times out."""
    app, link = make_application()
    future = app.request(read_request(destination=PEER))
    await clocked_test.advance(0)
    assert link.sent == 1

    link.broken = broken
    if not broken:
        link.ready.clear()
    asyncio.get_running_loop().set_exception_handler(lambda loop, context: None)
    await clocked_test.advance(ALL_RETRIES)
    assert future.done()
    assert isinstance(future.exception(), AbortPDU)
    assert future.exception().apduAbortRejectReason == AbortReason.tsmTimeout
    assert not app.asap.clientTransactions
