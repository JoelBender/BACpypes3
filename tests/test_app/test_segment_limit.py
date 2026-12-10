"""
Test Segment Limit
------------------

A device accepts at most Max_Segments_Accepted segments of a segmented
request (server) or segmented ComplexAck (client).  Without a limit the
reassembly buffer grows for as long as the peer keeps sending segments.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from bacpypes3.apdu import (
    AbortPDU,
    AbortReason,
    ComplexAckPDU,
    ConfirmedRequestPDU,
    SegmentAckPDU,
)
from bacpypes3.appservice import (
    ABORTED,
    AWAIT_RESPONSE,
    COMPLETED,
    SEGMENTED_CONFIRMATION,
    ClientSSM,
    ServerSSM,
)
from bacpypes3.basetypes import Segmentation
from bacpypes3.pdu import Address

SEGMENT = b"\x00" * 100


def make_sap(max_segments_accepted):
    sap = MagicMock()
    sap.device_object = None
    sap.numberOfApduRetries = 3
    sap.apduTimeout = 3000
    sap.applicationTimeout = 3000
    sap.segmentationSupported = Segmentation.segmentedBoth
    sap.segmentTimeout = 1500
    sap.maxSegmentsAccepted = max_segments_accepted
    sap.maxApduLengthAccepted = 1476
    sap.proposedWindowSize = 4
    sap.request = AsyncMock()
    sap.sap_request = AsyncMock()
    sap.sap_response = AsyncMock()
    sap.device_info_cache.get_device_info = AsyncMock(return_value=None)
    return sap


def request_segment(seq: int, more: bool) -> ConfirmedRequestPDU:
    apdu = ConfirmedRequestPDU(15, 5)  # writeProperty
    apdu.apduSeg = True
    apdu.apduMor = more
    apdu.apduSA = True
    apdu.apduMaxSegs = 7  # more than 64 segments
    apdu.apduMaxResp = 5
    apdu.apduSeq = seq
    apdu.apduWin = 4
    apdu.put_data(SEGMENT)
    return apdu


def sent(mock):
    return [call.args[0] for call in mock.await_args_list]


@pytest.mark.parametrize("max_segments_accepted", [2, 16])
async def test_server_accepts_max_segments(max_segments_accepted):
    sap = make_sap(max_segments_accepted)
    ssm = ServerSSM(sap, Address("1.2.3.4"))
    try:
        for seq in range(max_segments_accepted):
            await ssm.indication(request_segment(seq, seq < max_segments_accepted - 1))

        assert ssm.state == AWAIT_RESPONSE
        assert not any(isinstance(apdu, AbortPDU) for apdu in sent(sap.request))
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
        aborts = [apdu for apdu in sent(sap.request) if isinstance(apdu, AbortPDU)]
        assert len(aborts) == 1
        assert aborts[0].apduAbortRejectReason == AbortReason.bufferOverflow
        assert aborts[0].apduSrv
        assert len(ssm.segmentAPDU.pduData) == max_segments_accepted * len(SEGMENT)
        sap.sap_request.assert_not_awaited()
    finally:
        ssm.stop_timer()


def make_client_ssm(max_segments_accepted):
    """A client SSM that has received segment 0 of a segmented ComplexAck."""
    sap = make_sap(max_segments_accepted)
    ssm = ClientSSM(sap, Address("1.2.3.4"))
    ssm.invokeID = 5

    first = ComplexAckPDU(12, 5)
    first.apduSeg = True
    first.apduMor = True
    first.apduSeq = 0
    first.apduWin = 4
    first.put_data(SEGMENT)

    ssm.set_segmentation_context(first)
    ssm.segmentsReceived = 1
    ssm.actualWindowSize = 4
    ssm.lastSequenceNumber = 0
    ssm.initialSequenceNumber = 0
    ssm.state = SEGMENTED_CONFIRMATION
    return sap, ssm


def ack_segment(seq: int, more: bool) -> ComplexAckPDU:
    apdu = ComplexAckPDU(12, 5)
    apdu.apduSeg = True
    apdu.apduMor = more
    apdu.apduSeq = seq
    apdu.apduWin = 4
    apdu.put_data(SEGMENT)
    return apdu


async def test_client_accepts_max_segments():
    sap, ssm = make_client_ssm(16)
    try:
        for seq in range(1, 16):
            await ssm.segmented_confirmation(ack_segment(seq, seq < 15))

        assert ssm.state == COMPLETED
        assert not any(isinstance(apdu, AbortPDU) for apdu in sent(sap.request))
        responses = sent(sap.sap_response)
        assert len(responses) == 1
        assert len(responses[0].pduData) == 16 * len(SEGMENT)
    finally:
        ssm.stop_timer()


async def test_client_aborts_on_too_many_segments():
    sap, ssm = make_client_ssm(16)
    try:
        for seq in range(1, 30):
            await ssm.segmented_confirmation(ack_segment(seq, True))

        assert ssm.state == ABORTED
        aborts = [apdu for apdu in sent(sap.request) if isinstance(apdu, AbortPDU)]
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
