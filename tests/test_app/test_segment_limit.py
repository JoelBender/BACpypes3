"""
Test Segment Limit
------------------

A device accepts at most Max_Segments_Accepted segments of a segmented
request (server) or segmented ComplexAck (client), and at most that many
APDUs of Max_APDU_Length_Accepted of data.  Without a limit the reassembly
buffer grows for as long as the peer keeps sending segments.

Reassembly also only starts with segment zero and, for a server, with a
proposed window size in the range 1 to 127 (Clause 5.4.5.1, 5.4.4.2).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from bacpypes3.apdu import (
    AbortPDU,
    AbortReason,
    APCISequence,
    ComplexAckPDU,
    ConfirmedRequestPDU,
    SegmentAckPDU,
)
from bacpypes3.appservice import (
    ABORTED,
    AWAIT_CONFIRMATION,
    AWAIT_RESPONSE,
    COMPLETED,
    SEGMENTED_REQUEST,
    ClientSSM,
    ServerSSM,
)
from bacpypes3.basetypes import Segmentation
from bacpypes3.pdu import Address

MAX_APDU_LENGTH = 1476
SEGMENT = b"\x00" * 100

# larger than one APDU, four of them fill 16 segments worth of data
BIG_SEGMENT = b"\x00" * (4 * MAX_APDU_LENGTH)


def make_sap(max_segments_accepted):
    sap = MagicMock()
    sap.device_object = None
    sap.numberOfApduRetries = 3
    sap.apduTimeout = 3000
    sap.applicationTimeout = 3000
    sap.segmentationSupported = Segmentation.segmentedBoth
    sap.segmentTimeout = 1500
    sap.maxSegmentsAccepted = max_segments_accepted
    sap.maxApduLengthAccepted = MAX_APDU_LENGTH
    sap.proposedWindowSize = 4
    sap.request = AsyncMock()
    sap.sap_request = AsyncMock()
    sap.sap_response = AsyncMock()
    sap.device_info_cache.get_device_info = AsyncMock(return_value=None)
    return sap


def request_segment(
    seq: int, more: bool, data: bytes = SEGMENT, window: int = 4
) -> ConfirmedRequestPDU:
    apdu = ConfirmedRequestPDU(15, 5)  # writeProperty
    apdu.apduSeg = True
    apdu.apduMor = more
    apdu.apduSA = True
    apdu.apduMaxSegs = 7  # more than 64 segments
    apdu.apduMaxResp = 5
    apdu.apduSeq = seq
    apdu.apduWin = window
    apdu.put_data(data)
    return apdu


@pytest.fixture
def decodes(monkeypatch):
    """
    The filler segments are not service data, a request that does not decode
    is rejected, so pass the reassembled request to the application as is.
    """
    monkeypatch.setattr(APCISequence, "decode", staticmethod(lambda apdu: apdu))


def sent(mock):
    return [call.args[0] for call in mock.await_args_list]


def aborts_sent(mock):
    return [apdu for apdu in sent(mock) if isinstance(apdu, AbortPDU)]


@pytest.mark.parametrize("max_segments_accepted", [2, 16])
async def test_server_accepts_max_segments(max_segments_accepted, decodes):
    sap = make_sap(max_segments_accepted)
    ssm = ServerSSM(sap, Address("1.2.3.4"))
    try:
        for seq in range(max_segments_accepted):
            await ssm.indication(request_segment(seq, seq < max_segments_accepted - 1))

        assert ssm.state == AWAIT_RESPONSE
        assert not aborts_sent(sap.request)
        sap.sap_request.assert_awaited_once()
    finally:
        ssm.stop_timer()


@pytest.mark.parametrize("max_segments_accepted", [2, 16])
async def test_server_aborts_on_too_many_segments(max_segments_accepted):
    sap = make_sap(max_segments_accepted)
    ssm = ServerSSM(sap, Address("1.2.3.4"))
    try:
        for seq in range(max_segments_accepted + 10):
            await ssm.indication(request_segment(seq, True))

        assert ssm.state == ABORTED
        aborts = aborts_sent(sap.request)
        assert len(aborts) == 1
        assert aborts[0].apduAbortRejectReason == AbortReason.bufferOverflow
        assert aborts[0].apduSrv
        assert len(ssm.segmentAPDU.pduData) == max_segments_accepted * len(SEGMENT)
        sap.sap_request.assert_not_awaited()
    finally:
        ssm.stop_timer()


async def test_server_accepts_large_segments_that_fit(decodes):
    """
    A client that does not know the APDU size this device accepts may send
    larger segments, that is fine while the whole message fits.
    """
    sap = make_sap(16)
    ssm = ServerSSM(sap, Address("1.2.3.4"))
    try:
        for seq in range(4):
            await ssm.indication(request_segment(seq, seq < 3, BIG_SEGMENT))

        assert ssm.state == AWAIT_RESPONSE
        assert not aborts_sent(sap.request)
        sap.sap_request.assert_awaited_once()
    finally:
        ssm.stop_timer()


async def test_server_aborts_on_too_much_data():
    sap = make_sap(16)
    ssm = ServerSSM(sap, Address("1.2.3.4"))
    try:
        for seq in range(10):
            await ssm.indication(request_segment(seq, True, BIG_SEGMENT))

        assert ssm.state == ABORTED
        aborts = aborts_sent(sap.request)
        assert len(aborts) == 1
        assert aborts[0].apduAbortRejectReason == AbortReason.bufferOverflow
        assert len(ssm.segmentAPDU.pduData) == 4 * len(BIG_SEGMENT)
        assert ssm.segmentsReceived == 4
        sap.sap_request.assert_not_awaited()
    finally:
        ssm.stop_timer()


async def test_server_aborts_on_first_segment_too_large():
    sap = make_sap(16)
    ssm = ServerSSM(sap, Address("1.2.3.4"))
    try:
        data = b"\x00" * (16 * MAX_APDU_LENGTH + 1)
        await ssm.indication(request_segment(0, True, data))

        assert ssm.state == ABORTED
        assert [type(apdu) for apdu in sent(sap.request)] == [AbortPDU]
        assert sent(sap.request)[0].apduAbortRejectReason == AbortReason.bufferOverflow
        assert ssm.segmentAPDU is None
        sap.sap_request.assert_not_awaited()
    finally:
        ssm.stop_timer()


def ack_segment(seq: int, more: bool, data: bytes = SEGMENT) -> ComplexAckPDU:
    apdu = ComplexAckPDU(12, 5)
    apdu.apduSeg = True
    apdu.apduMor = more
    apdu.apduSeq = seq
    apdu.apduWin = 4
    apdu.put_data(data)
    return apdu


# a client receives segment 0 of a segmented ComplexAck while it waits for
# the confirmation, or while it is still sending a segmented request that
# the server has started to answer
CLIENT_ENTRY_STATES = [AWAIT_CONFIRMATION, SEGMENTED_REQUEST]


def make_client_ssm(max_segments_accepted, entry_state):
    """A client SSM that has sent a request and waits for the ack."""
    sap = make_sap(max_segments_accepted)
    ssm = ClientSSM(sap, Address("1.2.3.4"))
    ssm.invokeID = 5
    ssm.sentAllSegments = True
    ssm.state = entry_state
    return sap, ssm


@pytest.mark.parametrize("entry_state", CLIENT_ENTRY_STATES)
async def test_client_accepts_max_segments(entry_state):
    sap, ssm = make_client_ssm(16, entry_state)
    try:
        for seq in range(16):
            await ssm.confirmation(ack_segment(seq, seq < 15))

        assert ssm.state == COMPLETED
        assert not aborts_sent(sap.request)
        responses = sent(sap.sap_response)
        assert len(responses) == 1
        assert len(responses[0].pduData) == 16 * len(SEGMENT)
    finally:
        ssm.stop_timer()


@pytest.mark.parametrize("entry_state", CLIENT_ENTRY_STATES)
async def test_client_aborts_on_too_many_segments(entry_state):
    sap, ssm = make_client_ssm(16, entry_state)
    try:
        for seq in range(30):
            await ssm.confirmation(ack_segment(seq, True))
            if ssm.state == ABORTED:
                break

        assert ssm.state == ABORTED
        aborts = aborts_sent(sap.request)
        assert len(aborts) == 1
        assert aborts[0].apduAbortRejectReason == AbortReason.bufferOverflow
        assert not aborts[0].apduSrv
        assert len(ssm.segmentAPDU.pduData) == 16 * len(SEGMENT)

        # the application is told, too
        assert [type(apdu) for apdu in sent(sap.sap_response)] == [AbortPDU]
        assert not any(
            isinstance(apdu, SegmentAckPDU) for apdu in sent(sap.sap_response)
        )
    finally:
        ssm.stop_timer()


@pytest.mark.parametrize("entry_state", CLIENT_ENTRY_STATES)
async def test_client_aborts_on_too_much_data(entry_state):
    sap, ssm = make_client_ssm(16, entry_state)
    try:
        for seq in range(10):
            await ssm.confirmation(ack_segment(seq, True, BIG_SEGMENT))
            if ssm.state == ABORTED:
                break

        assert ssm.state == ABORTED
        aborts = aborts_sent(sap.request)
        assert len(aborts) == 1
        assert aborts[0].apduAbortRejectReason == AbortReason.bufferOverflow
        assert len(ssm.segmentAPDU.pduData) == 4 * len(BIG_SEGMENT)
        assert ssm.segmentsReceived == 4
        assert [type(apdu) for apdu in sent(sap.sap_response)] == [AbortPDU]
    finally:
        ssm.stop_timer()


@pytest.mark.parametrize("entry_state", CLIENT_ENTRY_STATES)
async def test_client_aborts_on_first_segment_too_large(entry_state):
    sap, ssm = make_client_ssm(16, entry_state)
    try:
        data = b"\x00" * (16 * MAX_APDU_LENGTH + 1)
        await ssm.confirmation(ack_segment(0, True, data))

        assert ssm.state == ABORTED
        assert [type(apdu) for apdu in sent(sap.request)] == [AbortPDU]
        assert sent(sap.request)[0].apduAbortRejectReason == AbortReason.bufferOverflow
        assert ssm.segmentAPDU is None
        assert [type(apdu) for apdu in sent(sap.sap_response)] == [AbortPDU]
    finally:
        ssm.stop_timer()


@pytest.mark.parametrize("seq", [1, 17, 255])
async def test_server_aborts_on_first_segment_not_zero(seq):
    """
    A segment of a request that is not being reassembled, for example one
    that follows an abort, does not start a new reassembly.
    """
    sap = make_sap(16)
    ssm = ServerSSM(sap, Address("1.2.3.4"))
    try:
        await ssm.indication(request_segment(seq, True))

        assert ssm.state == ABORTED
        assert [type(apdu) for apdu in sent(sap.request)] == [AbortPDU]
        abort = sent(sap.request)[0]
        assert abort.apduAbortRejectReason == AbortReason.invalidApduInThisState
        assert abort.apduSrv
        assert ssm.segmentAPDU is None
        sap.sap_request.assert_not_awaited()
    finally:
        ssm.stop_timer()


@pytest.mark.parametrize("window", [0, 128, 255])
async def test_server_aborts_on_window_size_out_of_range(window):
    sap = make_sap(16)
    ssm = ServerSSM(sap, Address("1.2.3.4"))
    try:
        await ssm.indication(request_segment(0, True, window=window))

        assert ssm.state == ABORTED
        assert [type(apdu) for apdu in sent(sap.request)] == [AbortPDU]
        abort = sent(sap.request)[0]
        assert abort.apduAbortRejectReason == AbortReason.windowSizeOutOfRange
        assert abort.apduSrv
        assert ssm.segmentAPDU is None
        sap.sap_request.assert_not_awaited()
    finally:
        ssm.stop_timer()


@pytest.mark.parametrize("window", [1, 127])
async def test_server_accepts_window_size_in_range(window):
    sap = make_sap(16)
    ssm = ServerSSM(sap, Address("1.2.3.4"))
    try:
        await ssm.indication(request_segment(0, True, window=window))

        assert ssm.state == SEGMENTED_REQUEST
        assert [type(apdu) for apdu in sent(sap.request)] == [SegmentAckPDU]
        assert 1 <= sent(sap.request)[0].apduWin <= window
    finally:
        ssm.stop_timer()


@pytest.mark.parametrize("entry_state", CLIENT_ENTRY_STATES)
@pytest.mark.parametrize("seq", [1, 17, 255])
async def test_client_aborts_on_first_segment_not_zero(entry_state, seq):
    sap, ssm = make_client_ssm(16, entry_state)
    try:
        await ssm.confirmation(ack_segment(seq, True))

        assert ssm.state == ABORTED
        assert [type(apdu) for apdu in sent(sap.request)] == [AbortPDU]
        abort = sent(sap.request)[0]
        assert abort.apduAbortRejectReason == AbortReason.invalidApduInThisState
        assert not abort.apduSrv
        assert ssm.segmentAPDU is None
        assert [type(apdu) for apdu in sent(sap.sap_response)] == [AbortPDU]
    finally:
        ssm.stop_timer()


@pytest.mark.parametrize(
    "segmentation_supported",
    [Segmentation.segmentedTransmit, Segmentation.noSegmentation],
)
async def test_client_aborts_on_segmented_ack_not_supported(segmentation_supported):
    """
    A client that can send a segmented request but not receive a segmented
    response aborts a segmented ComplexAck (Clause 5.4.4.2) with
    SEGMENTATION_NOT_SUPPORTED (Clause 18.10), the same as a client waiting
    for the confirmation.
    """
    sap, ssm = make_client_ssm(16, SEGMENTED_REQUEST)
    ssm.segmentationSupported = segmentation_supported
    try:
        await ssm.confirmation(ack_segment(0, True))

        assert ssm.state == ABORTED
        assert [type(apdu) for apdu in sent(sap.request)] == [AbortPDU]
        abort = sent(sap.request)[0]
        assert abort.apduAbortRejectReason == AbortReason.segmentationNotSupported
        assert not abort.apduSrv
        assert ssm.segmentAPDU is None

        responses = sent(sap.sap_response)
        assert [type(apdu) for apdu in responses] == [AbortPDU]
        assert (
            responses[0].apduAbortRejectReason == AbortReason.segmentationNotSupported
        )
    finally:
        ssm.stop_timer()


async def test_client_accepts_unsegmented_ack_not_supported():
    """Without segmented receive an unsegmented ComplexAck is still fine."""
    sap, ssm = make_client_ssm(16, SEGMENTED_REQUEST)
    ssm.segmentationSupported = Segmentation.segmentedTransmit
    try:
        ack = ComplexAckPDU(12, 5)
        ack.apduSeg = False
        ack.put_data(SEGMENT)
        await ssm.confirmation(ack)

        assert ssm.state == COMPLETED
        assert not sent(sap.request)
        assert [type(apdu) for apdu in sent(sap.sap_response)] == [ComplexAckPDU]
    finally:
        ssm.stop_timer()


@pytest.mark.parametrize(
    "segmentation_supported",
    [Segmentation.segmentedTransmit, Segmentation.noSegmentation],
)
async def test_client_aborts_on_segmented_confirmation_not_supported(
    segmentation_supported,
):
    """
    A client waiting for a confirmation that cannot receive a segmented
    ComplexAck tells the server, so it does not wait for segment acks
    (Clause 5.4.4.3), and the application gets SEGMENTATION_NOT_SUPPORTED
    (Clause 18.10), which read_object_list() falls back on.
    """
    sap, ssm = make_client_ssm(16, AWAIT_CONFIRMATION)
    ssm.segmentationSupported = segmentation_supported
    try:
        await ssm.confirmation(ack_segment(0, True))

        assert ssm.state == ABORTED
        assert [type(apdu) for apdu in sent(sap.request)] == [AbortPDU]
        abort = sent(sap.request)[0]
        assert abort.apduAbortRejectReason == AbortReason.segmentationNotSupported
        assert not abort.apduSrv
        assert ssm.segmentAPDU is None

        responses = sent(sap.sap_response)
        assert [type(apdu) for apdu in responses] == [AbortPDU]
        assert (
            responses[0].apduAbortRejectReason == AbortReason.segmentationNotSupported
        )
    finally:
        ssm.stop_timer()
