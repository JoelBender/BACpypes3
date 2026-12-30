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
import gc
import logging

import pytest

from bacpypes3.apdu import (
    AbortPDU,
    AbortReason,
    ReadPropertyACK,
    ReadPropertyRequest,
    WhoIsRequest,
    WritePropertyRequest,
)
from bacpypes3.app import Application, DeviceInfoCache
from bacpypes3.appservice import ApplicationServiceAccessPoint
from bacpypes3.basetypes import Segmentation
from bacpypes3.comm import Server, bind
from bacpypes3.constructeddata import Any
from bacpypes3.debugging import ModuleLogger
from bacpypes3.errors import NetworkDown
from bacpypes3.ipv4.app import BBMDApplication, ForeignApplication, NormalApplication
from bacpypes3.local.device import DeviceObject
from bacpypes3.pdu import Address, IPv4Address
from bacpypes3.primitivedata import ObjectIdentifier, OctetString, Real

from ..test_local.trendlog_support import Network, analog_value, settle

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
        self.down = False
        self.sent = 0

    async def indication(self, pdu):
        await self.ready.wait()
        if self.broken:
            raise OSError("network is down")
        if self.down:
            raise NetworkDown()
        self.sent += 1


class SlowApplication(Application):
    """Never answers a request."""

    async def do_ReadPropertyRequest(self, apdu):
        pass


class AnsweringApplication(Application):
    """Answers a request with a complex ack."""

    async def do_ReadPropertyRequest(self, apdu):
        await self.response(
            ReadPropertyACK(
                objectIdentifier=apdu.objectIdentifier,
                propertyIdentifier=apdu.propertyIdentifier,
                propertyValue=Any(Real(1.0)),
                context=apdu,
            )
        )


@pytest.fixture
async def task_exceptions():
    """The exceptions the event loop is told nothing retrieved."""
    loop = asyncio.get_running_loop()
    contexts = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda loop, context: contexts.append(context))
    try:
        yield contexts
    finally:
        loop.set_exception_handler(previous)


def make_application(application_class=None):
    app = (application_class or SlowApplication)()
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
async def test_retries_not_sent(clocked_test, task_exceptions, caplog, broken):
    """A retry counts when it has to wait for the link layer or the send
    fails, so the request still times out.  A failed send is a warning, once,
    not an exception in a task."""
    app, link = make_application()
    future = app.request(read_request(destination=PEER))
    await clocked_test.advance(0)
    assert link.sent == 1

    link.broken = broken
    if not broken:
        link.ready.clear()
    await clocked_test.advance(ALL_RETRIES)
    await settle()
    assert future.done()
    assert isinstance(future.exception(), AbortPDU)
    assert future.exception().apduAbortRejectReason == AbortReason.tsmTimeout
    assert not app.asap.clientTransactions

    gc.collect()
    await settle()
    assert task_exceptions == []
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == (1 if broken else 0)
    if broken:
        assert "network is down" in warnings[0].getMessage()


async def test_request_not_sent_is_a_warning(clocked_test, task_exceptions, caplog):
    """The first send of a request fails, it is retried and the failure is
    a warning rather than an exception in a task."""
    app, link = make_application()
    link.broken = True
    future = app.request(read_request(destination=PEER))
    app.request(WhoIsRequest(destination=PEER))
    await clocked_test.advance(ALL_RETRIES)
    await settle()
    assert future.exception().apduAbortRejectReason == AbortReason.tsmTimeout

    gc.collect()
    await settle()
    assert task_exceptions == []
    messages = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert sum("request not sent" in m for m in messages) == 2


@pytest.mark.parametrize("error", ["broken", "down", None])
async def test_close_while_retry_waits(clocked_test, task_exceptions, error):
    """Close while a retry is waiting for the link layer.  The retry is
    canceled, and nothing goes wrong when the link layer comes back."""
    app, link = make_application()
    future = app.request(read_request(destination=PEER))
    await clocked_test.advance(0)
    assert link.sent == 1

    link.ready.clear()
    await clocked_test.advance(TIMEOUT_MS / 1000 * 1.5)
    tr = app.asap.clientTransactions[0]
    retry = tr._timer_expired_request
    assert retry is not None and not retry.done()

    app.close()
    check_aborted(future)
    await settle()
    assert retry.cancelled()

    link.broken = error == "broken"
    link.down = error == "down"
    link.ready.set()
    await clocked_test.advance(ALL_RETRIES)
    assert link.sent == 1

    gc.collect()
    await settle()
    assert task_exceptions == []


async def test_communication_error_after_abort(clocked_test, task_exceptions):
    """A send that started outside Application.request() fails after the
    transaction was aborted, the transaction isn't completed again."""
    app, link = make_application()
    link.ready.clear()
    apdu = read_request(destination=PEER)
    apdu.apduInvokeID = 1
    sending = asyncio.ensure_future(app.asap.sap_indication(apdu))
    await clocked_test.advance(0)
    assert len(app.asap.clientTransactions) == 1

    app.close()
    link.down = True
    link.ready.set()
    await clocked_test.advance(0)
    await settle()
    assert sending.done()
    assert sending.exception() is None
    assert task_exceptions == []


async def test_close_while_answering(clocked_test, task_exceptions, caplog):
    """Close while the reply to a client is waiting for the link layer.  The
    transaction has already completed, so close() doesn't abort it."""
    app, link = make_application(AnsweringApplication)
    link.ready.clear()
    apdu = read_request().encode()
    apdu.pduSource = PEER
    apdu.apduInvokeID = 1
    apdu.apduSeg = apdu.apduMor = apdu.apduSA = False
    apdu.apduMaxSegs = 0
    apdu.apduMaxResp = 5
    delivery = asyncio.ensure_future(link.response(apdu.encode()))
    await settle()
    assert not delivery.done()

    app.close()
    link.ready.set()
    await clocked_test.advance(ALL_RETRIES)
    await settle()
    assert delivery.done()
    assert delivery.exception() is None
    assert link.sent == 1
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR] == []

    gc.collect()
    await settle()
    assert task_exceptions == []


async def test_request_after_close(clocked_test):
    """Nothing is sent after close, a confirmed request is aborted."""
    app, link = make_application()
    app.close()

    future = app.request(read_request(destination=PEER))
    check_aborted(future)
    assert not app._requests

    future = app.request(WhoIsRequest(destination=PEER))
    assert future.result() is None

    await clocked_test.advance(ALL_RETRIES)
    assert link.sent == 0
    assert not app.asap.clientTransactions


async def test_cov_refresh_after_close(clocked_test, task_exceptions):
    """A COV subscription made by a closed application isn't refreshed, and
    leaving its context doesn't try to unsubscribe."""
    network = Network()
    network.source.add_object(analog_value(value=1.0, covIncrement=1.0))
    requests = []
    original = network.source.do_SubscribeCOVRequest

    async def do_SubscribeCOVRequest(apdu):
        requests.append((clocked_test.time, apdu.lifetime))
        await original(apdu)

    network.source.do_SubscribeCOVRequest = do_SubscribeCOVRequest
    try:
        async with network.logger.change_of_value(
            network.source_address, ObjectIdentifier("analog-value,1"), lifetime=10
        ) as scm:
            await clocked_test(5)
            network.logger.close()
            await clocked_test(20)
        assert scm.refresh_subscription_handle.cancelled()
        assert requests == [(0, 10)]
    finally:
        network.close()

    gc.collect()
    await settle()
    assert task_exceptions == []
