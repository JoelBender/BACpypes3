"""
Test Application Service Stack
------------------------------

These tests drive a real ApplicationServiceAccessPoint with the state machine
harness and the virtual clock.  The peer below it plays the network, it sends
encoded APDUs up as if they came from clients and matches the decoded APDUs
that come back down.  The application above it keeps the requests it gets
without answering, so the server transactions stay open.
"""

from __future__ import annotations

import asyncio
import hashlib

import pytest

from bacpypes3.apdu import (
    APDU,
    AbortPDU,
    AbortReason,
    ComplexAckPDU,
    ConfirmedRequestPDU,
    Error,
    ErrorPDU,
    ReadPropertyACK,
    ReadPropertyRequest,
    RejectPDU,
    RejectReason,
    SegmentAckPDU,
    SimpleAckPDU,
    WritePropertyRequest,
)
from bacpypes3.app import DeviceInfoCache
from bacpypes3.appservice import SEGMENTED_REQUEST, ApplicationServiceAccessPoint
from bacpypes3.basetypes import ErrorCode, Segmentation
from bacpypes3.comm import ApplicationServiceElement, Server, bind
from bacpypes3.constructeddata import Any
from bacpypes3.local.device import DeviceObject
from bacpypes3.pdu import (
    PDU,
    Address,
    GlobalBroadcast,
    LocalBroadcast,
    RemoteBroadcast,
)
from bacpypes3.primitivedata import OctetString

from ..state_machine import ServerStateMachine

PEER = Address("192.168.0.99")
MAX_APDU_LENGTH = 1476
MAX_SEGMENTS_ACCEPTED = 16


class TPeer(ServerStateMachine):
    """Sits below the access point and plays the network."""

    async def send(self, apdu) -> None:
        await self.response(apdu.encode())

    async def indication(self, pdu) -> None:
        await self.receive(APDU.decode(pdu))


class TApplication(ApplicationServiceElement):
    """Sits above the access point and keeps the requests."""

    def __init__(self) -> None:
        ApplicationServiceElement.__init__(self)
        self.requests = []
        self.confirmations = []

    async def indication(self, apdu) -> None:
        self.requests.append(apdu)

    async def confirmation(self, apdu) -> None:
        self.confirmations.append(apdu)


class TStack:
    def __init__(self, clocked_test) -> None:
        self.clocked_test = clocked_test

        device = DeviceObject(objectIdentifier=("device", 999), objectName="dut")
        device.maxApduLengthAccepted = MAX_APDU_LENGTH
        device.maxSegmentsAccepted = MAX_SEGMENTS_ACCEPTED

        self.sap = ApplicationServiceAccessPoint(
            device_object=device, device_info_cache=DeviceInfoCache()
        )
        self.app = TApplication()
        self.peer = TPeer(name="peer")
        bind(self.app, self.sap, self.peer)

    async def run(self, time_limit: float = 0.5) -> None:
        """
        Run the peer for less than the application timeout, so requests the
        application has not answered are still open afterwards.  Requests
        waiting for segments are freed by Twait_for_seg (4 seconds, four
        times APDU_Segment_Timeout), tests that want that run longer.
        """
        await self.peer.run()
        await self.clocked_test.advance(time_limit)
        assert self.peer.is_success_state

    def transactions_with(self, address: Address) -> int:
        return sum(tr.pdu_address == address for tr in self.sap.serverTransactions)

    def check_client_transactions(self, count: int) -> None:
        """From a call transition, the client transactions still open."""
        assert len(self.sap.clientTransactions) == count

    def check_receiving(self, address: Address, count: int) -> None:
        """From a call transition, the transactions still receiving."""
        receiving = [
            tr
            for tr in self.sap.serverTransactions
            if tr.pdu_address == address and tr.state == SEGMENTED_REQUEST
        ]
        assert len(receiving) == count


# the service data of a WriteProperty request that takes all of the
# segments the device accepts
SEGMENT_SIZE = 1400
WRITE_DATA = (
    WritePropertyRequest(
        objectIdentifier=("analogValue", 1),
        propertyIdentifier="description",
        propertyValue=Any(
            OctetString(b"\x00" * (MAX_SEGMENTS_ACCEPTED * SEGMENT_SIZE - 20))
        ),
    )
    .encode()
    .pduData
)


def read_request(invoke_id: int, source: Address = PEER) -> ConfirmedRequestPDU:
    """An unsegmented ReadProperty request."""
    apdu = ReadPropertyRequest(
        objectIdentifier=("device", 999), propertyIdentifier="objectName"
    ).encode()
    apdu.pduSource = source
    apdu.apduInvokeID = invoke_id
    apdu.apduSeg = False
    apdu.apduMor = False
    apdu.apduSA = True
    apdu.apduMaxSegs = 4
    apdu.apduMaxResp = 5
    return apdu


def write_segment(
    invoke_id: int,
    seq: int,
    more: bool = True,
    data: bytes | None = None,
    source: Address = PEER,
) -> ConfirmedRequestPDU:
    """
    One segment of the WriteProperty request, past the end of the request
    data the segments are filled with zeros.
    """
    if data is None:
        data = WRITE_DATA[seq * SEGMENT_SIZE : (seq + 1) * SEGMENT_SIZE]
        data = data or b"\x00" * SEGMENT_SIZE

    apdu = ConfirmedRequestPDU(15, invoke_id)  # writeProperty
    apdu.pduSource = source
    apdu.apduSeg = True
    apdu.apduMor = more
    apdu.apduSA = True
    apdu.apduMaxSegs = 4
    apdu.apduMaxResp = 5
    apdu.apduSeq = seq
    apdu.apduWin = 16
    apdu.put_data(data)
    return apdu


def abort_to(source: Address, invoke_id: int, reason: AbortReason) -> dict:
    """Match criteria for an abort from the server to the client."""
    return {
        "pduDestination": source,
        "apduSrv": True,
        "apduInvokeID": invoke_id,
        "apduAbortRejectReason": reason,
    }


#
#   Segmented requests
#


def send_segments(state, count: int, last: bool):
    """
    Send segments 0 to count - 1 of a request with invoke ID 1 and match the
    segment acks.  The access point proposes a window of two, so it acks
    segment zero and then every even segment, and always the last one.
    """
    for seq in range(count):
        is_last = last and (seq == count - 1)
        state = state.send(write_segment(1, seq, more=not is_last))
        if (seq % 2 == 0) or is_last:
            state = state.receive(SegmentAckPDU, apduSrv=True, apduSeq=seq)
    return state


async def test_segmented_request_within_limits(clocked_test):
    """A client that stays within Max_Segments_Accepted is not affected."""
    assert -(-len(WRITE_DATA) // SEGMENT_SIZE) == MAX_SEGMENTS_ACCEPTED
    stack = TStack(clocked_test)

    send_segments(stack.peer.start_state, MAX_SEGMENTS_ACCEPTED, last=True).success()
    await stack.run()

    # the application gets the whole request, waiting for an answer
    assert len(stack.app.requests) == 1
    request = stack.app.requests[0]
    assert isinstance(request, WritePropertyRequest)
    assert request.pduSource == PEER
    assert stack.transactions_with(PEER) == 1


async def test_segmented_request_too_many_segments(clocked_test):
    """
    One segment more than Max_Segments_Accepted is aborted with
    buffer-overflow, a segment that follows does not start a new reassembly
    and is aborted too, and nothing is left open.
    """
    stack = TStack(clocked_test)

    state = send_segments(stack.peer.start_state, MAX_SEGMENTS_ACCEPTED, last=False)
    state = state.send(write_segment(1, MAX_SEGMENTS_ACCEPTED)).receive(
        AbortPDU, **abort_to(PEER, 1, AbortReason.bufferOverflow)
    )
    state = state.send(write_segment(1, MAX_SEGMENTS_ACCEPTED + 1)).receive(
        AbortPDU, **abort_to(PEER, 1, AbortReason.invalidApduInThisState)
    )
    state.success()
    await stack.run()

    assert not stack.app.requests
    assert not stack.sap.serverTransactions


async def test_segmented_request_too_much_data(clocked_test):
    """
    Segments larger than Max_APDU_Length_Accepted are accepted until the
    data would be more than Max_Segments_Accepted of them.
    """
    stack = TStack(clocked_test)
    data = b"\x00" * (4 * MAX_APDU_LENGTH)

    state = stack.peer.start_state
    state = state.send(write_segment(1, 0, data=data)).receive(SegmentAckPDU, apduSeq=0)
    state = state.send(write_segment(1, 1, data=data))
    state = state.send(write_segment(1, 2, data=data)).receive(SegmentAckPDU, apduSeq=2)
    state = state.send(write_segment(1, 3, data=data))
    state = state.send(write_segment(1, 4, data=data)).receive(
        AbortPDU, **abort_to(PEER, 1, AbortReason.bufferOverflow)
    )
    state.success()
    await stack.run()

    assert not stack.app.requests
    assert not stack.sap.serverTransactions


#
#   Segmented request limits
#


def start_segmented(state, invoke_id: int, source: Address = PEER):
    """Send segment zero of a request and match the segment ack."""
    return state.send(write_segment(invoke_id, 0, source=source)).receive(
        SegmentAckPDU, pduDestination=source, apduInvokeID=invoke_id, apduSeq=0
    )


def test_segmented_request_limit_defaults():
    sap = ApplicationServiceAccessPoint()
    assert sap.maxSegmentedRequests == 256
    assert sap.maxSegmentedRequestsPerPeer == 64


@pytest.mark.parametrize("limit", [1, 4, 64])
async def test_segmented_requests_per_peer(clocked_test, limit):
    """
    A client can be sending at most maxSegmentedRequestsPerPeer segmented
    requests, the first segment of the next one is aborted with
    out-of-resources.  When the segment timer frees them there is room
    again.
    """
    stack = TStack(clocked_test)
    stack.sap.maxSegmentedRequestsPerPeer = limit

    state = stack.peer.start_state
    for invoke_id in range(limit):
        state = start_segmented(state, invoke_id)
    state = state.send(write_segment(limit, 0)).receive(
        AbortPDU, **abort_to(PEER, limit, AbortReason.outOfResources)
    )
    state = state.call(stack.check_receiving, PEER, limit)

    # the client stops sending, Twait_for_seg (four seconds) frees them
    state = state.timeout(4.5).call(stack.check_receiving, PEER, 0)
    state = start_segmented(state, limit + 1)
    state.success()
    await stack.run(time_limit=5.0)


async def test_segmented_requests_per_peer_unsegmented(clocked_test):
    """Unsegmented requests are not limited."""
    stack = TStack(clocked_test)
    stack.sap.maxSegmentedRequestsPerPeer = 2

    state = stack.peer.start_state
    state = start_segmented(state, 0)
    state = start_segmented(state, 1)
    state = state.send(write_segment(2, 0)).receive(
        AbortPDU, **abort_to(PEER, 2, AbortReason.outOfResources)
    )

    # nothing comes back for requests that are accepted
    state = state.send(read_request(3)).send(read_request(4))
    state.timeout(0.1).success()
    await stack.run()

    assert [type(apdu) for apdu in stack.app.requests] == [ReadPropertyRequest] * 2
    assert stack.transactions_with(PEER) == 4


async def test_segmented_requests_per_peer_received(clocked_test):
    """
    A segmented request that has been received completely and waits for the
    application is no longer counted.
    """
    stack = TStack(clocked_test)
    stack.sap.maxSegmentedRequestsPerPeer = 1

    state = send_segments(stack.peer.start_state, MAX_SEGMENTS_ACCEPTED, last=True)
    state = start_segmented(state, 2)
    state.success()
    await stack.run()

    assert len(stack.app.requests) == 1
    assert stack.transactions_with(PEER) == 2


async def test_segmented_requests_per_peer_other_peer(clocked_test):
    """The limit for one client does not affect another."""
    stack = TStack(clocked_test)
    stack.sap.maxSegmentedRequestsPerPeer = 2
    other = Address("192.168.0.100")

    state = stack.peer.start_state
    state = start_segmented(state, 0)
    state = start_segmented(state, 1)
    state = state.send(write_segment(2, 0)).receive(
        AbortPDU, **abort_to(PEER, 2, AbortReason.outOfResources)
    )
    state = start_segmented(state, 0, source=other)
    state = start_segmented(state, 1, source=other)
    state.call(stack.check_receiving, other, 2).success()
    await stack.run()


async def test_segmented_requests_per_peer_duplicate(clocked_test):
    """
    A retransmitted segment belongs to its open transaction, it is not a new
    one and is not aborted when the client is at the limit.
    """
    stack = TStack(clocked_test)
    stack.sap.maxSegmentedRequestsPerPeer = 2

    state = stack.peer.start_state
    state = start_segmented(state, 0)
    state = start_segmented(state, 1)

    # segment zero again is out of order, the transaction asks for segment one
    state = state.send(write_segment(1, 0)).receive(
        SegmentAckPDU, apduInvokeID=1, apduNak=True
    )
    state.call(stack.check_receiving, PEER, 2).success()
    await stack.run()


async def test_segmented_requests_total(clocked_test):
    """
    At most maxSegmentedRequests are being received from all clients
    together, a new one beyond that is aborted, an unsegmented request is
    not.
    """
    stack = TStack(clocked_test)
    stack.sap.maxSegmentedRequests = 4
    sources = [Address(f"192.168.0.{10 + i}") for i in range(5)]

    state = stack.peer.start_state
    for source in sources[:4]:
        state = start_segmented(state, 0, source=source)
    state = state.send(write_segment(0, 0, source=sources[4])).receive(
        AbortPDU, **abort_to(sources[4], 0, AbortReason.outOfResources)
    )
    state = state.send(read_request(1, source=sources[4]))
    state.timeout(0.1).success()
    await stack.run()

    assert len(stack.sap.serverTransactions) == 5
    assert [apdu.pduSource for apdu in stack.app.requests] == [sources[4]]


async def test_segmented_requests_per_peer_default(clocked_test):
    """
    With the default limit the memory one client can hold is bounded by the
    limit times a whole reassembly.  The segment timer frees them when the
    client stops sending.
    """
    stack = TStack(clocked_test)
    limit = stack.sap.maxSegmentedRequestsPerPeer

    state = stack.peer.start_state
    for invoke_id in range(limit):
        state = start_segmented(state, invoke_id)
    state = state.send(write_segment(limit, 0)).receive(
        AbortPDU, **abort_to(PEER, limit, AbortReason.outOfResources)
    )
    state.call(stack.check_receiving, PEER, limit).success()
    await stack.run(time_limit=5.0)

    assert not stack.sap.serverTransactions
    assert not stack.app.requests


@pytest.mark.parametrize("limit", [None, 0])
async def test_segmented_requests_no_limit(clocked_test, limit):
    stack = TStack(clocked_test)
    stack.sap.maxSegmentedRequests = limit
    stack.sap.maxSegmentedRequestsPerPeer = limit

    state = stack.peer.start_state
    for invoke_id in range(256):
        state = start_segmented(state, invoke_id)
    state.call(stack.check_receiving, PEER, 256).success()
    await stack.run()


class SlowDeviceInfoCache(DeviceInfoCache):
    """A cache that has to look things up, so a new transaction waits."""

    async def get_device_info(self, addr):
        await asyncio.sleep(0.01)
        return await super().get_device_info(addr)


class TRecorder(Server):
    """Sits below the access point and keeps what it sends."""

    def __init__(self) -> None:
        Server.__init__(self)
        self.sent = []

    async def indication(self, pdu) -> None:
        self.sent.append(APDU.decode(pdu))


async def test_segmented_requests_concurrent(clocked_test):
    """
    First segments that arrive together count while their transactions are
    still deciding (IDLE), they are not all let through.
    """
    sap = ApplicationServiceAccessPoint(device_info_cache=SlowDeviceInfoCache())
    sap.segmentationSupported = Segmentation.segmentedBoth
    sap.maxSegmentsAccepted = MAX_SEGMENTS_ACCEPTED
    sap.maxSegmentedRequestsPerPeer = 4
    recorder = TRecorder()
    bind(TApplication(), sap, recorder)

    for invoke_id in range(6):
        asyncio.ensure_future(sap.confirmation(write_segment(invoke_id, 0).encode()))
    await clocked_test.advance(0.1)

    acks = [apdu for apdu in recorder.sent if isinstance(apdu, SegmentAckPDU)]
    aborts = [apdu for apdu in recorder.sent if isinstance(apdu, AbortPDU)]
    assert sorted(apdu.apduInvokeID for apdu in acks) == [0, 1, 2, 3]
    assert sorted(apdu.apduInvokeID for apdu in aborts) == [4, 5]
    assert all(a.apduAbortRejectReason == AbortReason.outOfResources for a in aborts)

    for tr in list(sap.serverTransactions):
        tr.stop_timer()


#
#   Unexpected PDUs while the server is responding
#


async def test_await_response_segment_ack(clocked_test):
    """
    A SegmentAck from the client while the application is working on the
    request is aborted to the client and to the application (135-2024
    5.4.5.3 UnexpectedPDU_Received).
    """
    stack = TStack(clocked_test)

    segment_ack = SegmentAckPDU(False, False, 1, 0, 1)
    segment_ack.pduSource = PEER

    state = stack.peer.start_state.send(read_request(1))
    state = state.send(segment_ack).receive(
        AbortPDU, **abort_to(PEER, 1, AbortReason.invalidApduInThisState)
    )
    state.success()
    await stack.run()

    assert len(stack.app.requests) == 2
    abort = stack.app.requests[1]
    assert isinstance(abort, AbortPDU)
    assert abort.apduSrv
    assert abort.apduInvokeID == 1
    assert abort.apduAbortRejectReason == AbortReason.invalidApduInThisState
    assert not stack.sap.serverTransactions


class TAnsweringApplication(TApplication):
    """Answers ReadProperty requests with an ack that has to be segmented."""

    def __init__(self, size: int = 3000, data: bytes | None = None) -> None:
        TApplication.__init__(self)
        self.data = b"\x00" * size if data is None else data

    async def indication(self, apdu) -> None:
        await super().indication(apdu)
        if isinstance(apdu, ReadPropertyRequest):
            ack = ReadPropertyACK(
                objectIdentifier=apdu.objectIdentifier,
                propertyIdentifier=apdu.propertyIdentifier,
                propertyValue=Any(OctetString(self.data)),
                context=apdu,
            )
            await self.response(ack)


@pytest.mark.parametrize("segmented", [False, True])
async def test_segmented_response_confirmed_request(clocked_test, segmented):
    """
    A request from the client while the server is sending a segmented
    response is aborted to the client, the application is not told (135-2024
    5.4.5.4 UnexpectedPDU_Received).  This differs from 135.1-2011 13.1.2
    steps 5 and 6, which expect a retried request to be ignored.
    """
    stack = TStack(clocked_test)
    stack.app = TAnsweringApplication()
    stack.sap.serviceElement = None
    bind(stack.app, stack.sap)

    retry = write_segment(1, 0) if segmented else read_request(1)

    state = stack.peer.start_state.send(read_request(1))
    state = state.receive(ComplexAckPDU, apduSeg=True, apduMor=True, apduSeq=0)
    state = state.send(retry).receive(
        AbortPDU, **abort_to(PEER, 1, AbortReason.invalidApduInThisState)
    )
    state.success()
    await stack.run()

    assert len(stack.app.requests) == 1
    assert not stack.sap.serverTransactions


#
#   Aborts received
#


def abort_from(source: Address, invoke_id: int, server: bool, reason) -> AbortPDU:
    """An abort from the peer."""
    apdu = AbortPDU(server, invoke_id, reason)
    apdu.pduSource = source
    return apdu


async def test_segmented_request_abort_received(clocked_test):
    """
    An abort from the client while the server is receiving a segmented
    request ends the transaction, nothing is sent back to the client
    (135-2024 5.4.5.2 AbortPDU_Received).
    """
    stack = TStack(clocked_test)

    state = stack.peer.start_state.send(write_segment(1, 0))
    state = state.receive(SegmentAckPDU, apduSrv=True, apduSeq=0)
    state = state.send(abort_from(PEER, 1, False, AbortReason.other))
    state.timeout(0.1).success()
    await stack.run()

    assert not stack.app.requests
    assert not stack.sap.serverTransactions


async def test_segmented_response_abort_received(clocked_test):
    """
    An abort from the client while the server is sending a segmented
    response is passed to the application, nothing is sent back to the
    client (135-2024 5.4.5.4 AbortPDU_Received).
    """
    stack = TStack(clocked_test)
    stack.app = TAnsweringApplication()
    stack.sap.serviceElement = None
    bind(stack.app, stack.sap)

    state = stack.peer.start_state.send(read_request(1))
    state = state.receive(ComplexAckPDU, apduSeg=True, apduMor=True, apduSeq=0)
    state = state.send(abort_from(PEER, 1, False, AbortReason.other))
    state.timeout(0.1).success()
    await stack.run()

    assert len(stack.app.requests) == 2
    abort = stack.app.requests[1]
    assert isinstance(abort, AbortPDU)
    assert not abort.apduSrv
    assert abort.apduAbortRejectReason == AbortReason.other
    assert not stack.sap.serverTransactions


async def test_segmented_confirmation_abort_received(clocked_test):
    """
    An abort from the server while the client is receiving a segmented
    response is passed to the application with the server's reason, nothing
    is sent back to the server (135-2024 5.4.4.4 AbortPDU_Received).
    """
    stack = TStack(clocked_test)

    request = ReadPropertyRequest(
        objectIdentifier=("device", 1), propertyIdentifier="objectName"
    )
    request.pduDestination = PEER
    request.apduInvokeID = 1

    segment = ComplexAckPDU(12, 1)  # readProperty
    segment.pduSource = PEER
    segment.apduSeg = True
    segment.apduMor = True
    segment.apduSeq = 0
    segment.apduWin = 2
    segment.put_data(b"\x00" * 1000)

    state = stack.peer.start_state.receive(ConfirmedRequestPDU, apduInvokeID=1)
    state = state.send(segment)
    state = state.receive(SegmentAckPDU, apduSrv=False, apduSeq=0)
    state = state.send(abort_from(PEER, 1, True, AbortReason.outOfResources))
    state.timeout(0.1).success()

    asyncio.ensure_future(stack.app.request(request))
    await stack.run()

    assert len(stack.app.confirmations) == 1
    abort = stack.app.confirmations[0]
    assert isinstance(abort, AbortPDU)
    assert abort.apduSrv
    assert abort.apduAbortRejectReason == AbortReason.outOfResources
    assert not stack.sap.clientTransactions


@pytest.mark.parametrize("unexpected", ["request", "segment_ack"])
async def test_segmented_request_unexpected_pdu(clocked_test, unexpected):
    """
    An unsegmented request or a SegmentAck from the client while the server
    is receiving a segmented request is aborted to the client only, the
    application has not seen the request and is not told (135-2024 5.4.5.2
    UnexpectedPDU_Received).
    """
    stack = TStack(clocked_test)

    if unexpected == "request":
        apdu = read_request(1)
    else:
        apdu = SegmentAckPDU(False, False, 1, 0, 1)
        apdu.pduSource = PEER

    state = stack.peer.start_state.send(write_segment(1, 0))
    state = state.receive(SegmentAckPDU, apduSrv=True, apduSeq=0)
    state = state.send(apdu).receive(
        AbortPDU, **abort_to(PEER, 1, AbortReason.invalidApduInThisState)
    )
    state.timeout(0.1).success()
    await stack.run()

    assert not stack.app.requests
    assert not stack.sap.serverTransactions


#
#   The application takes too long to answer
#


@pytest.mark.parametrize("segmented", [False, True])
async def test_await_response_timeout(clocked_test, segmented):
    """
    When the application has not answered within the device's APDU_Timeout
    (Tout) the request is aborted to the client and to the application with
    application-exceeded-reply-time (135-2024 5.4.5.3 Timeout).
    """
    stack = TStack(clocked_test)
    stack.sap.device_object.apduTimeout = 2000

    state = stack.peer.start_state
    if segmented:
        state = send_segments(state, MAX_SEGMENTS_ACCEPTED, last=True)
    else:
        state = state.send(read_request(1))
    state = state.timeout(1.9).receive(
        AbortPDU, **abort_to(PEER, 1, AbortReason.applicationExceededReplyTime)
    )
    state.success()
    await stack.run(2.5)

    assert len(stack.app.requests) == 2
    abort = stack.app.requests[1]
    assert isinstance(abort, AbortPDU)
    assert abort.apduSrv
    assert abort.apduInvokeID == 1
    assert abort.apduAbortRejectReason == AbortReason.applicationExceededReplyTime
    assert not stack.sap.serverTransactions


async def test_await_response_timeout_override(clocked_test):
    """
    The access point's applicationTimeout, when it is set, is used instead
    of the device's APDU_Timeout.
    """
    stack = TStack(clocked_test)
    assert stack.sap.applicationTimeout is None
    stack.sap.applicationTimeout = 500

    state = stack.peer.start_state.send(read_request(1))
    state = state.timeout(0.4).receive(
        AbortPDU, **abort_to(PEER, 1, AbortReason.applicationExceededReplyTime)
    )
    state.success()
    await stack.run(1.0)

    assert len(stack.app.requests) == 2
    assert not stack.sap.serverTransactions


#
#   Duplicates while the application is working on the request
#


@pytest.mark.parametrize("seq", [MAX_SEGMENTS_ACCEPTED - 1, 3])
async def test_await_response_duplicate_segment(clocked_test, seq):
    """
    A segment of the request that arrives again after the whole request has
    been received, for example because the client lost the final SegmentAck,
    is acked again with the last sequence number and not passed to the
    application (135-2024 5.4.5.3 DuplicateSegmentReceived).
    """
    stack = TStack(clocked_test)

    state = send_segments(stack.peer.start_state, MAX_SEGMENTS_ACCEPTED, last=True)
    state = state.send(
        write_segment(1, seq, more=(seq != MAX_SEGMENTS_ACCEPTED - 1))
    ).receive(
        SegmentAckPDU,
        pduDestination=PEER,
        apduNak=False,
        apduSrv=True,
        apduInvokeID=1,
        apduSeq=MAX_SEGMENTS_ACCEPTED - 1,
        apduWin=2,
    )
    state.timeout(0.1).success()
    await stack.run()

    assert len(stack.app.requests) == 1
    assert stack.transactions_with(PEER) == 1


@pytest.mark.parametrize("segmented", [False, True])
async def test_await_response_duplicate_unsegmented(clocked_test, segmented):
    """
    After an unsegmented request a retry is discarded (135-2024 5.4.5.3
    DuplicateRequestReceived).  A segment with the same invoke ID has no
    last sequence number to ack, it is discarded too.
    """
    stack = TStack(clocked_test)

    retry = write_segment(1, 0) if segmented else read_request(1)

    state = stack.peer.start_state.send(read_request(1)).send(retry)
    state.timeout(0.1).success()
    await stack.run()

    assert len(stack.app.requests) == 1
    assert stack.transactions_with(PEER) == 1


#
#   Duplicate and out-of-order segments
#

# each step sends a segment (sequence number, more follows) and expects a
# SegmentAck ("ack" or "nak" with a sequence number) or nothing, the
# window is two segments so Ndup is two (135-2024 5.4.1)
DUPLICATES = [
    (0, True, ("ack", 0)),
    (1, True, None),
    (1, True, None),  # DuplicateSegmentReceived
    (1, True, None),  # DuplicateSegmentReceived
    (1, True, ("nak", 1)),  # TooManyDuplicateSegmentsReceived
    (2, True, None),
    (3, True, ("ack", 3)),  # the window starts again after segment 1
    (4, False, ("ack", 4)),
]
OUT_OF_ORDER = [
    (0, True, ("ack", 0)),
    (1, True, None),
    (3, True, ("nak", 1)),  # SegmentReceivedOutOfOrder
    (2, True, None),
    (3, True, ("ack", 3)),  # the window starts again after segment 1
    (4, False, ("ack", 4)),
]
# 135.1-2011 13.1.4, the first segment again before the second, there is
# nothing received in the window yet so it is out of order (135.1 expects
# a positive ack, 135-2024 a negative one)
FIRST_SEGMENT_AGAIN = [
    (0, True, ("ack", 0)),
    (0, True, ("nak", 0)),
    (1, True, None),
    (2, True, ("ack", 2)),
    (3, False, ("ack", 3)),
]
SCENARIOS = {
    "duplicates": DUPLICATES,
    "out_of_order": OUT_OF_ORDER,
    "first_segment_again": FIRST_SEGMENT_AGAIN,
}


def split_data(data: bytes, steps) -> list:
    """Split the data into as many chunks as the scenario has segments."""
    count = max(seq for seq, _, _ in steps) + 1
    size = -(-len(data) // count)
    return [data[i * size : (i + 1) * size] for i in range(count)]


def run_scenario(state, steps, segment, server: bool):
    """Send the segments of the scenario and match the SegmentAcks."""
    for seq, more, expect in steps:
        state = state.send(segment(seq, more))
        if expect is None:
            state = state.timeout(0.01)
        else:
            kind, ack_seq = expect
            state = state.receive(
                SegmentAckPDU,
                apduNak=(kind == "nak"),
                apduSrv=server,
                apduInvokeID=1,
                apduSeq=ack_seq,
                apduWin=2,
            )
    return state


@pytest.mark.parametrize("scenario", SCENARIOS)
async def test_segmented_request_duplicates(clocked_test, scenario):
    """
    The server receiving a segmented request (135-2024 5.4.5.2).
    """
    stack = TStack(clocked_test)
    steps = SCENARIOS[scenario]

    data = (
        WritePropertyRequest(
            objectIdentifier=("analogValue", 1),
            propertyIdentifier="description",
            propertyValue=Any(OctetString(b"\x00" * 500)),
        )
        .encode()
        .pduData
    )
    chunks = split_data(data, steps)

    def segment(seq, more):
        return write_segment(1, seq, more=more, data=chunks[seq])

    run_scenario(stack.peer.start_state, steps, segment, server=True).success()
    await stack.run()

    assert len(stack.app.requests) == 1
    assert isinstance(stack.app.requests[0], WritePropertyRequest)


@pytest.mark.parametrize("scenario", SCENARIOS)
async def test_segmented_confirmation_duplicates(clocked_test, scenario):
    """
    The client receiving a segmented ComplexAck (135-2024 5.4.4.4).
    """
    stack = TStack(clocked_test)
    steps = SCENARIOS[scenario]

    request = ReadPropertyRequest(
        objectIdentifier=("device", 1), propertyIdentifier="description"
    )
    request.pduDestination = PEER
    request.apduInvokeID = 1

    data = (
        ReadPropertyACK(
            objectIdentifier=("device", 1),
            propertyIdentifier="description",
            propertyValue=Any(OctetString(b"\x00" * 500)),
        )
        .encode()
        .pduData
    )
    chunks = split_data(data, steps)

    def segment(seq, more):
        apdu = ComplexAckPDU(12, 1)  # readProperty
        apdu.pduSource = PEER
        apdu.apduSeg = True
        apdu.apduMor = more
        apdu.apduSeq = seq
        apdu.apduWin = 2
        apdu.put_data(chunks[seq])
        return apdu

    state = stack.peer.start_state.receive(ConfirmedRequestPDU, apduInvokeID=1)
    run_scenario(state, steps, segment, server=False).success()

    asyncio.ensure_future(stack.app.request(request))
    await stack.run()

    assert len(stack.app.confirmations) == 1
    assert isinstance(stack.app.confirmations[0], ReadPropertyACK)
    assert not stack.sap.clientTransactions


#
#   PDUs that match no transaction
#


def no_transaction_pdu(kind: str):
    """A PDU from the peer with invoke ID 7, which no transaction has."""
    if kind == "segmented_complex_ack":
        apdu = ComplexAckPDU(12, 7)
        apdu.apduSeg = True
        apdu.apduMor = True
        apdu.apduSeq = 0
        apdu.apduWin = 2
        apdu.put_data(b"\x00" * 10)
    elif kind == "complex_ack":
        apdu = ComplexAckPDU(12, 7)
        apdu.apduSeg = False
        apdu.apduMor = False
        apdu.put_data(b"\x00" * 10)
    elif kind == "segment_ack_server":
        apdu = SegmentAckPDU(False, True, 7, 0, 1)
    elif kind == "segment_ack_client":
        apdu = SegmentAckPDU(False, False, 7, 0, 1)
    elif kind == "simple_ack":
        apdu = SimpleAckPDU(15, 7)
    elif kind == "error":
        apdu = ErrorPDU(12, 7)
    elif kind == "reject":
        apdu = RejectPDU(7, 0)
    elif kind == "abort_server":
        apdu = AbortPDU(True, 7, AbortReason.other)
    elif kind == "abort_client":
        apdu = AbortPDU(False, 7, AbortReason.other)
    else:
        raise ValueError(kind)
    apdu.pduSource = PEER
    return apdu


@pytest.mark.parametrize(
    "kind, server",
    [
        # 135-2024 5.4.4.1 UnexpectedSegmentInfoReceived
        ("segmented_complex_ack", False),
        ("segment_ack_server", False),
        # 135-2024 5.4.5.1 UnexpectedPDU_Received
        ("segment_ack_client", True),
    ],
)
async def test_no_transaction_aborted(clocked_test, kind, server):
    """
    A PDU that shows the peer has an active transaction this device does not
    know about is aborted, so the peer stops retrying.
    """
    stack = TStack(clocked_test)

    state = stack.peer.start_state.send(no_transaction_pdu(kind)).receive(
        AbortPDU,
        pduDestination=PEER,
        apduSrv=server,
        apduInvokeID=7,
        apduAbortRejectReason=AbortReason.invalidApduInThisState,
    )
    state.timeout(0.1).success()
    await stack.run()

    assert not stack.app.requests
    assert not stack.app.confirmations
    assert not stack.sap.clientTransactions
    assert not stack.sap.serverTransactions


@pytest.mark.parametrize(
    "kind",
    [
        "complex_ack",
        "simple_ack",
        "error",
        "reject",
        "abort_server",
        "abort_client",
    ],
)
async def test_no_transaction_ignored(clocked_test, kind):
    """
    Other PDUs that match no transaction are dropped, nothing is sent and
    the application is not told (135-2024 5.4.4.1 UnexpectedPDU_Received,
    5.4.5.1 AbortPDU_Received).
    """
    stack = TStack(clocked_test)

    state = stack.peer.start_state.send(no_transaction_pdu(kind))
    state.timeout(0.1).success()
    await stack.run()

    assert not stack.app.requests
    assert not stack.app.confirmations
    assert not stack.sap.clientTransactions
    assert not stack.sap.serverTransactions


#
#   A stray SegmentAck while the client waits for the response
#


async def test_await_confirmation_segment_ack(clocked_test):
    """
    A SegmentAck from the server while the client waits for the response to
    an unsegmented request is discarded, it does not cut the wait from
    APDU_Timeout to APDU_Segment_Timeout (135-2024 5.4.4.3
    SegmentACK_Received).
    """
    stack = TStack(clocked_test)
    assert stack.sap.device_object.apduTimeout == 3000
    assert stack.sap.device_object.apduSegmentTimeout == 1000

    request = ReadPropertyRequest(
        objectIdentifier=("device", 1), propertyIdentifier="objectName"
    )
    request.pduDestination = PEER
    request.apduInvokeID = 1

    segment_ack = SegmentAckPDU(False, True, 1, 0, 1)
    segment_ack.pduSource = PEER

    state = stack.peer.start_state.receive(ConfirmedRequestPDU, apduInvokeID=1)
    state = state.timeout(0.5).send(segment_ack)
    state = state.timeout(2.4).receive(ConfirmedRequestPDU, apduInvokeID=1)
    state.success()

    asyncio.ensure_future(stack.app.request(request))
    await stack.run(3.2)

    assert not stack.app.confirmations
    for tr in list(stack.sap.clientTransactions):
        tr.stop_timer()


#
#   Window size
#


def first_response_segment(window: int) -> ComplexAckPDU:
    """The first segment of a segmented ReadProperty ack from the peer."""
    apdu = ComplexAckPDU(12, 1)  # readProperty
    apdu.pduSource = PEER
    apdu.apduSeg = True
    apdu.apduMor = True
    apdu.apduSeq = 0
    apdu.apduWin = window
    apdu.put_data(b"\x00" * 100)
    return apdu


def read_from_peer() -> ReadPropertyRequest:
    request = ReadPropertyRequest(
        objectIdentifier=("device", 1), propertyIdentifier="description"
    )
    request.pduDestination = PEER
    request.apduInvokeID = 1
    return request


@pytest.mark.parametrize("proposed, actual", [(16, 2), (2, 2), (1, 1)])
async def test_segmented_complex_ack_window(clocked_test, proposed, actual):
    """
    The client's ActualWindowSize is no larger than the window the server
    proposes or the client's own proposed window (135-2024 5.4.4.3
    SegmentedComplexACK_Received).
    """
    stack = TStack(clocked_test)
    assert stack.sap.proposedWindowSize == 2

    state = stack.peer.start_state.receive(ConfirmedRequestPDU, apduInvokeID=1)
    state = state.send(first_response_segment(proposed))
    state = state.receive(SegmentAckPDU, apduSrv=False, apduSeq=0, apduWin=actual)
    state.success()

    asyncio.ensure_future(stack.app.request(read_from_peer()))
    await stack.run()

    for tr in list(stack.sap.clientTransactions):
        tr.stop_timer()


async def test_segmented_complex_ack_window_zero(clocked_test):
    """
    A segmented response that proposes a window of zero has no valid
    ActualWindowSize, it is aborted to the server and the application with
    window-size-out-of-range.
    """
    stack = TStack(clocked_test)

    state = stack.peer.start_state.receive(ConfirmedRequestPDU, apduInvokeID=1)
    state = state.send(first_response_segment(0))
    state = state.receive(
        AbortPDU,
        pduDestination=PEER,
        apduSrv=False,
        apduInvokeID=1,
        apduAbortRejectReason=AbortReason.windowSizeOutOfRange,
    )
    state.timeout(0.1).success()

    asyncio.ensure_future(stack.app.request(read_from_peer()))
    await stack.run()

    assert len(stack.app.confirmations) == 1
    abort = stack.app.confirmations[0]
    assert isinstance(abort, AbortPDU)
    assert abort.apduAbortRejectReason == AbortReason.windowSizeOutOfRange
    assert not stack.sap.clientTransactions


def sender_window_steps(state, segment_type, server: bool):
    """
    The peer acks the first segment with a window of two, gets segments one
    and two, sends a duplicate ack with a window of one, gets both segments
    again after Tseg (the window is still two), then acks them and gets
    segments three and four.
    """

    def segment_ack(seq, window):
        apdu = SegmentAckPDU(False, server, 1, seq, window)
        apdu.pduSource = PEER
        return apdu

    state = state.receive(segment_type, apduSeq=0)
    state = state.send(segment_ack(0, 2))
    state = state.receive(segment_type, apduSeq=1).receive(segment_type, apduSeq=2)
    state = state.send(segment_ack(0, 1))  # DuplicateACK_Received
    state = state.receive(segment_type, apduSeq=1).receive(segment_type, apduSeq=2)
    state = state.send(segment_ack(2, 2))  # NewACK_Received
    state = state.receive(segment_type, apduSeq=3).receive(segment_type, apduSeq=4)
    return state


async def test_segmented_response_window(clocked_test):
    """
    The server sending a segmented response changes ActualWindowSize only on
    a new SegmentAck (135-2024 5.4.5.4 DuplicateACK_Received,
    NewACK_Received).
    """
    stack = TStack(clocked_test)
    stack.app = TAnsweringApplication(size=8000)
    stack.sap.serviceElement = None
    bind(stack.app, stack.sap)

    state = stack.peer.start_state.send(read_request(1))
    sender_window_steps(state, ComplexAckPDU, server=False).success()
    await stack.run(1.5)

    for tr in list(stack.sap.serverTransactions):
        tr.stop_timer()


async def test_segmented_request_window(clocked_test):
    """
    The client sending a segmented request changes ActualWindowSize only on
    a new SegmentAck (135-2024 5.4.4.2 DuplicateACK_Received,
    NewACK_Received).
    """
    stack = TStack(clocked_test)

    request = WritePropertyRequest(
        objectIdentifier=("analogValue", 1),
        propertyIdentifier="description",
        propertyValue=Any(OctetString(b"\x00" * 8000)),
    )
    request.pduDestination = PEER
    request.apduInvokeID = 1

    sender_window_steps(
        stack.peer.start_state, ConfirmedRequestPDU, server=True
    ).success()

    asyncio.ensure_future(stack.app.request(request))
    await stack.run(1.5)

    for tr in list(stack.sap.clientTransactions):
        tr.stop_timer()


#
#   Answers before the client has sent all of its segments
#


def write_to_peer(size: int) -> WritePropertyRequest:
    """A WriteProperty request to the peer that has to be segmented."""
    request = WritePropertyRequest(
        objectIdentifier=("analogValue", 1),
        propertyIdentifier="description",
        propertyValue=Any(OctetString(b"\x00" * size)),
    )
    request.pduDestination = PEER
    request.apduInvokeID = 1
    return request


def error_from_peer() -> ErrorPDU:
    """An Error answer to the WriteProperty request."""
    apdu = Error(
        errorClass="property",
        errorCode="writeAccessDenied",
        service_choice=15,  # writeProperty
        invoke_id=1,
    ).encode()
    apdu.pduSource = PEER
    return apdu


def reject_from_peer() -> RejectPDU:
    apdu = RejectPDU(1, 0)
    apdu.pduSource = PEER
    return apdu


async def test_segmented_request_early_error(clocked_test):
    """
    An Error before the client has sent all of its segments is aborted to
    the server and the application (135-2024 5.4.4.2 UnexpectedPDU_Received).
    """
    stack = TStack(clocked_test)

    state = stack.peer.start_state.receive(ConfirmedRequestPDU, apduSeq=0)
    state = state.send(error_from_peer()).receive(
        AbortPDU,
        pduDestination=PEER,
        apduSrv=False,
        apduInvokeID=1,
        apduAbortRejectReason=AbortReason.invalidApduInThisState,
    )
    state.timeout(0.1).success()

    asyncio.ensure_future(stack.app.request(write_to_peer(8000)))
    await stack.run()

    assert len(stack.app.confirmations) == 1
    abort = stack.app.confirmations[0]
    assert isinstance(abort, AbortPDU)
    assert abort.apduAbortRejectReason == AbortReason.invalidApduInThisState
    assert not stack.sap.clientTransactions


async def test_segmented_request_final_error(clocked_test):
    """
    An Error after the client has sent its last segment, before the final
    SegmentAck, goes to the application (135-2024 5.4.4.2
    ErrorPDU_Received).
    """
    stack = TStack(clocked_test)

    segment_ack = SegmentAckPDU(False, True, 1, 0, 2)
    segment_ack.pduSource = PEER

    state = stack.peer.start_state.receive(ConfirmedRequestPDU, apduSeq=0)
    state = state.send(segment_ack)
    state = state.receive(ConfirmedRequestPDU, apduSeq=1, apduMor=False)
    state = state.send(error_from_peer())
    state.timeout(0.1).success()

    asyncio.ensure_future(stack.app.request(write_to_peer(2000)))
    await stack.run()

    assert len(stack.app.confirmations) == 1
    error = stack.app.confirmations[0]
    assert isinstance(error, Error)
    assert error.errorCode == ErrorCode.writeAccessDenied
    assert not stack.sap.clientTransactions


async def test_segmented_request_early_reject(clocked_test):
    """
    A Reject before the client has sent all of its segments goes to the
    application (135-2024 5.4.4.2 RejectPDU_Received).
    """
    stack = TStack(clocked_test)

    state = stack.peer.start_state.receive(ConfirmedRequestPDU, apduSeq=0)
    state = state.send(reject_from_peer())
    state.timeout(0.1).success()

    asyncio.ensure_future(stack.app.request(write_to_peer(8000)))
    await stack.run()

    assert len(stack.app.confirmations) == 1
    assert isinstance(stack.app.confirmations[0], RejectPDU)
    assert not stack.sap.clientTransactions


#
#   The window field in the segments that are sent
#


def proposed_window_steps(state, segment_type, server: bool):
    """
    The peer acks the first segment with a window of one, the next segment
    still carries the proposed window of two (135-2024 5.4.2.3 FillWindow).
    """
    segment_ack = SegmentAckPDU(False, server, 1, 0, 1)
    segment_ack.pduSource = PEER

    state = state.receive(segment_type, apduSeq=0, apduWin=2)
    state = state.send(segment_ack)
    state = state.receive(segment_type, apduSeq=1, apduWin=2)
    return state


async def test_segmented_response_proposed_window(clocked_test):
    """The server sending a segmented response."""
    stack = TStack(clocked_test)
    stack.app = TAnsweringApplication(size=8000)
    stack.sap.serviceElement = None
    bind(stack.app, stack.sap)

    state = stack.peer.start_state.send(read_request(1))
    proposed_window_steps(state, ComplexAckPDU, server=False).success()
    await stack.run()

    for tr in list(stack.sap.serverTransactions):
        tr.stop_timer()


async def test_segmented_request_proposed_window(clocked_test):
    """The client sending a segmented request."""
    stack = TStack(clocked_test)

    proposed_window_steps(
        stack.peer.start_state, ConfirmedRequestPDU, server=True
    ).success()

    asyncio.ensure_future(stack.app.request(write_to_peer(8000)))
    await stack.run()

    for tr in list(stack.sap.clientTransactions):
        tr.stop_timer()


#
#   Messages longer than 256 segments
#


def unique_data(size: int) -> bytes:
    """Data where no two segments are the same."""
    blocks = (hashlib.sha256(i.to_bytes(4, "big")).digest() for i in range(size))
    return b"".join(blocks)[:size]


class TSegmentReceiver(Server):
    """
    Sits below the access point and receives the segments it sends, acking
    the first one and then every window of two and the last one.  Segments
    out of order are ignored, the sender's Tseg retransmit recovers.
    """

    def __init__(self, segment_type, server: bool, limit: int) -> None:
        Server.__init__(self)
        self.segment_type = segment_type
        self.server = server
        self.limit = limit
        self.data = []
        self.since_ack = 0
        self.done = False

    async def indication(self, pdu) -> None:
        apdu = APDU.decode(pdu)
        if not (isinstance(apdu, self.segment_type) and apdu.apduSeg):
            return
        if self.done or (len(self.data) >= self.limit):
            return
        if apdu.apduSeq != len(self.data) % 256:
            return

        self.data.append(apdu.pduData)
        self.since_ack += 1
        if (len(self.data) == 1) or (self.since_ack == 2) or (not apdu.apduMor):
            self.since_ack = 0
            self.done = not apdu.apduMor

            ack = SegmentAckPDU(False, self.server, apdu.apduInvokeID, apdu.apduSeq, 2)
            ack.pduSource = PEER
            asyncio.ensure_future(self.response(ack.encode()))


async def test_segmented_response_more_than_256_segments(clocked_test):
    """
    A segmented response longer than 256 segments is sent in order, the
    sequence number wraps but the segment does not start over (135-2024
    5.4.2.3 FillWindow, 'sequence-number' modulo 256).
    """
    stack = TStack(clocked_test)
    data = unique_data(300 * 45)  # 50 octet segments carry 45 octets
    stack.app = TAnsweringApplication(data=data)
    stack.sap.serviceElement = None
    bind(stack.app, stack.sap)

    receiver = TSegmentReceiver(ComplexAckPDU, server=False, limit=400)
    bind(stack.sap, receiver)

    request = read_request(1)
    request.apduMaxSegs = 7  # more than 64
    request.apduMaxResp = 0  # 50 octets
    await stack.sap.confirmation(request.encode())
    await clocked_test.advance(0.5)

    expected = (
        ReadPropertyACK(
            objectIdentifier=("device", 999),
            propertyIdentifier="objectName",
            propertyValue=Any(OctetString(data)),
        )
        .encode()
        .pduData
    )
    assert len(receiver.data) > 256
    assert receiver.done
    assert b"".join(receiver.data) == expected
    assert not stack.sap.serverTransactions


async def test_segmented_request_more_than_256_segments(clocked_test):
    """
    A segmented request longer than 256 segments is sent in order, the
    sequence number wraps but the segment does not start over.
    """
    stack = TStack(clocked_test)
    data = unique_data(300 * 1470)

    receiver = TSegmentReceiver(ConfirmedRequestPDU, server=True, limit=400)
    bind(stack.sap, receiver)

    request = WritePropertyRequest(
        objectIdentifier=("analogValue", 1),
        propertyIdentifier="description",
        propertyValue=Any(OctetString(data)),
    )
    request.pduDestination = PEER
    request.apduInvokeID = 1
    expected = request.encode().pduData

    asyncio.ensure_future(stack.app.request(request))
    await clocked_test.advance(0.5)

    assert len(receiver.data) > 256
    assert receiver.done
    assert b"".join(receiver.data) == expected

    for tr in list(stack.sap.clientTransactions):
        tr.stop_timer()


#
#   Waiting for the next segment, Twait_for_seg
#


async def test_segmented_request_wait_for_segment(clocked_test):
    """
    The server receiving a segmented request waits Twait_for_seg, four times
    APDU_Segment_Timeout, for the next segment, then ends the transaction
    without sending anything (135-2024 5.4.1, 5.4.5.2 Timeout).
    """
    stack = TStack(clocked_test)
    assert stack.sap.device_object.apduSegmentTimeout == 1000

    state = stack.peer.start_state.send(write_segment(1, 0))
    state = state.receive(SegmentAckPDU, apduSrv=True, apduSeq=0)
    state = state.send(write_segment(1, 1)).timeout(3.5)
    state = state.send(write_segment(1, 2))
    state = state.receive(SegmentAckPDU, apduSrv=True, apduSeq=2)
    state = state.timeout(3.9).call(stack.check_receiving, PEER, 1)
    state.timeout(0.2).call(stack.check_receiving, PEER, 0).success()
    await stack.run(8.0)

    assert not stack.app.requests
    assert not stack.sap.serverTransactions


async def test_segmented_confirmation_wait_for_segment(clocked_test):
    """
    The client receiving a segmented response waits Twait_for_seg for the
    next segment, then ends the transaction and tells the application
    (135-2024 5.4.1, 5.4.4.4 Timeout).
    """
    stack = TStack(clocked_test)

    def segment(seq):
        apdu = first_response_segment(2)
        apdu.apduSeq = seq
        return apdu

    state = stack.peer.start_state.receive(ConfirmedRequestPDU, apduInvokeID=1)
    state = state.send(segment(0))
    state = state.receive(SegmentAckPDU, apduSrv=False, apduSeq=0)
    state = state.send(segment(1)).timeout(3.5)
    state = state.send(segment(2))
    state = state.receive(SegmentAckPDU, apduSrv=False, apduSeq=2)
    state = state.timeout(3.9).call(stack.check_client_transactions, 1)
    state.timeout(0.2).call(stack.check_client_transactions, 0).success()

    asyncio.ensure_future(stack.app.request(read_from_peer()))
    await stack.run(8.0)

    assert len(stack.app.confirmations) == 1
    abort = stack.app.confirmations[0]
    assert isinstance(abort, AbortPDU)
    assert not abort.apduSrv
    assert abort.apduAbortRejectReason == AbortReason.tsmTimeout
    assert not stack.sap.clientTransactions


#
#   The client gives up, TSM_TIMEOUT
#


async def test_await_confirmation_final_timeout(clocked_test):
    """
    The client sends the request and Number_Of_APDU_Retries retries, then
    tells the application with tsm-timeout (135-2024 5.4.4.3 FinalTimeout).
    """
    stack = TStack(clocked_test)
    assert stack.sap.device_object.numberOfApduRetries == 3

    state = stack.peer.start_state
    for _ in range(4):
        state = state.receive(ConfirmedRequestPDU, apduInvokeID=1)
    state.timeout(3.1).success()

    asyncio.ensure_future(stack.app.request(read_from_peer()))
    await stack.run(13.0)

    assert len(stack.app.confirmations) == 1
    abort = stack.app.confirmations[0]
    assert isinstance(abort, AbortPDU)
    assert not abort.apduSrv
    assert abort.apduAbortRejectReason == AbortReason.tsmTimeout
    assert not stack.sap.clientTransactions


async def test_segmented_request_final_timeout(clocked_test):
    """
    The client sending a segmented request that is not acked resends the
    window Number_Of_APDU_Retries times, then tells the application with
    tsm-timeout (135-2024 5.4.4.2 FinalTimeout).  It does not start over
    from the first segment as 135.1-2011 13.1.10 expects.
    """
    stack = TStack(clocked_test)

    state = stack.peer.start_state
    for _ in range(4):
        state = state.receive(ConfirmedRequestPDU, apduSeq=0)
    state.timeout(1.1).success()

    asyncio.ensure_future(stack.app.request(write_to_peer(8000)))
    await stack.run(5.0)

    assert len(stack.app.confirmations) == 1
    abort = stack.app.confirmations[0]
    assert isinstance(abort, AbortPDU)
    assert abort.apduAbortRejectReason == AbortReason.tsmTimeout
    assert not stack.sap.clientTransactions


#
#   Confirmed requests sent to a broadcast address
#


@pytest.mark.parametrize(
    "destination",
    [LocalBroadcast(), RemoteBroadcast(5), GlobalBroadcast()],
    ids=["local", "remote", "global"],
)
@pytest.mark.parametrize("segmented", [False, True])
async def test_confirmed_broadcast(clocked_test, destination, segmented):
    """
    A confirmed request sent to a broadcast address is ignored, nothing is
    sent back and the application is not told (135-2024 5.4.5.1
    ConfirmedBroadcastReceived).
    """
    stack = TStack(clocked_test)

    request = write_segment(1, 0) if segmented else read_request(1)
    request.pduDestination = destination

    stack.peer.start_state.send(request).timeout(0.1).success()
    await stack.run()

    assert not stack.app.requests
    assert not stack.sap.serverTransactions


#
#   Requests that cannot be decoded are rejected
#


def malformed_request(service: int, data: bytes) -> ConfirmedRequestPDU:
    """An unsegmented confirmed request with the given service data."""
    apdu = ConfirmedRequestPDU(service, 1)
    apdu.pduSource = PEER
    apdu.apduSeg = False
    apdu.apduMor = False
    apdu.apduSA = True
    apdu.apduMaxSegs = 4
    apdu.apduMaxResp = 5
    apdu.put_data(data)
    return apdu


@pytest.mark.parametrize(
    "service, data, reason",
    [
        # 135.1 13.4.3, the tag runs past the end of the data
        (12, bytes.fromhex("0c0200"), RejectReason.invalidTag),
        # 135.1 13.4.4, the property identifier is missing, INVALID_TAG is
        # one of the reasons the test accepts
        (12, bytes.fromhex("0c02000001"), RejectReason.invalidTag),
        # a service the device does not know
        (255, b"", RejectReason.unrecognizedService),
    ],
    ids=["invalid-tag", "missing-parameter", "unrecognized-service"],
)
async def test_malformed_request_rejected(clocked_test, service, data, reason):
    """
    A confirmed request that cannot be decoded is rejected to the client
    and the application never sees it (135-2024 18.9, 135.1 13.4).
    """
    stack = TStack(clocked_test)

    state = stack.peer.start_state.send(malformed_request(service, data))
    state = state.receive(
        RejectPDU,
        pduDestination=PEER,
        apduInvokeID=1,
        apduAbortRejectReason=reason,
    )
    state.timeout(0.1).success()
    await stack.run()

    assert not stack.app.requests
    assert not stack.sap.serverTransactions


async def test_malformed_segmented_request_rejected(clocked_test):
    """
    A segmented request whose service data cannot be decoded once all of
    the segments have arrived is rejected to the client.
    """
    stack = TStack(clocked_test)

    state = stack.peer.start_state.send(write_segment(1, 0, data=b"\x0c\x02"))
    state = state.receive(SegmentAckPDU, apduSrv=True, apduSeq=0)
    state = state.send(write_segment(1, 1, more=False, data=b"\x00"))
    state = state.receive(SegmentAckPDU, apduSrv=True, apduSeq=1)
    state = state.receive(
        RejectPDU,
        pduDestination=PEER,
        apduInvokeID=1,
        apduAbortRejectReason=RejectReason.invalidTag,
    )
    state.timeout(0.1).success()
    await stack.run()

    assert not stack.app.requests
    assert not stack.sap.serverTransactions


#
#   The client accepts too few segments
#


async def test_segmented_response_too_many_segments(clocked_test):
    """
    A response that needs more segments than the client's max-segments-accepted
    is aborted to the client with BUFFER_OVERFLOW (135-2024 5.4.5.3
    CannotSendSegmentedComplexACK case (c), 135.1 13.1.12.3 step 4).
    """
    stack = TStack(clocked_test)
    stack.app = TAnsweringApplication(5000)
    stack.sap.serviceElement = None
    bind(stack.app, stack.sap)

    request = read_request(1)
    request.apduMaxSegs = 1  # two segments

    state = stack.peer.start_state.send(request)
    state = state.receive(AbortPDU, **abort_to(PEER, 1, AbortReason.bufferOverflow))
    state.timeout(0.1).success()
    await stack.run()

    assert len(stack.app.requests) == 1
    assert not stack.sap.serverTransactions


#
#   Segment only when needed
#


class TSizeRecorder(TSegmentReceiver):
    """Receives the segments like its parent and keeps the encoded sizes."""

    def __init__(self) -> None:
        TSegmentReceiver.__init__(self, ComplexAckPDU, server=False, limit=100)
        self.sizes = []
        self.segmented = []

    async def indication(self, pdu) -> None:
        data = bytes(pdu.pduData)
        apdu = APDU.decode(PDU(data))
        if isinstance(apdu, ComplexAckPDU):
            self.sizes.append(len(data))
            self.segmented.append(apdu.apduSeg)
        await super().indication(PDU(data))


def ack_data_of_length(length: int) -> bytes:
    """Octet string data that makes the ReadPropertyACK service data this long."""
    for size in range(length):
        ack = ReadPropertyACK(
            objectIdentifier=("device", 999),
            propertyIdentifier="objectName",
            propertyValue=Any(OctetString(b"\x00" * size)),
        )
        if len(ack.encode().pduData) == length:
            return b"\x00" * size
    raise ValueError(length)


@pytest.mark.parametrize(
    "length, sizes",
    [
        (46, [49]),
        (47, [50]),
        (48, [50, 8]),
        (90, [50, 50]),
        (91, [50, 50, 6]),
    ],
)
async def test_segment_only_when_needed(clocked_test, length, sizes):
    """
    A reply that fits in the client's Max_APDU_Length_Accepted is not
    segmented, a larger one is sent in segments as large as possible
    (135.1 13.1.11).  An unsegmented ComplexACK header is three octets, a
    segmented one five.
    """
    stack = TStack(clocked_test)
    stack.app = TAnsweringApplication(data=ack_data_of_length(length))
    stack.sap.serviceElement = None
    bind(stack.app, stack.sap)

    recorder = TSizeRecorder()
    bind(stack.sap, recorder)

    request = read_request(1)
    request.apduMaxResp = 0  # 50 octets
    await stack.sap.confirmation(request.encode())
    await clocked_test.advance(0.5)

    assert recorder.sizes == sizes
    assert recorder.segmented == [len(sizes) > 1] * len(sizes)
    assert not stack.sap.serverTransactions
