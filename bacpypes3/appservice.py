"""
Application Layer
"""

from __future__ import annotations

import asyncio

from typing import (
    Any,
    Callable,
    List,
    Optional,
    Tuple,
)

from .debugging import ModuleLogger, DebugContents, bacpypes_debugging
from .comm import Client, ServiceAccessPoint
from .errors import CommuncationError, RejectException

from .pdu import Address, PDU
from .basetypes import Segmentation
from .apdu import (
    encode_max_segments_accepted,
    decode_max_segments_accepted,
    encode_max_apdu_length_accepted,
    decode_max_apdu_length_accepted,
    APCISequence,
    APDU,
    AbortPDU,
    AbortReason,
    ComplexAckPDU,
    ConfirmedRequestPDU,
    Error,
    ErrorPDU,
    RejectPDU,
    RejectReason,
    SegmentAckPDU,
    SimpleAckPDU,
    UnconfirmedRequestPDU,
    confirmed_request_types,
)

# some debugging
_debug = 0
_log = ModuleLogger(globals())

#
#   SSM - Segmentation State Machine
#

# transaction states
IDLE = 0
SEGMENTED_REQUEST = 1
AWAIT_CONFIRMATION = 2
AWAIT_RESPONSE = 3
SEGMENTED_RESPONSE = 4
SEGMENTED_CONFIRMATION = 5
COMPLETED = 6
ABORTED = 7


@bacpypes_debugging
class SSM(DebugContents):
    transactionLabels = [
        "IDLE",
        "SEGMENTED_REQUEST",
        "AWAIT_CONFIRMATION",
        "AWAIT_RESPONSE",
        "SEGMENTED_RESPONSE",
        "SEGMENTED_CONFIRMATION",
        "COMPLETED",
        "ABORTED",
    ]

    _debug: Callable[..., None]
    _exception: Callable[..., None]
    _debug_contents: Tuple[str, ...] = (
        "ssmSAP",
        "device_object",
        "device_info",
        "invokeID",
        "state",
        "segmentAPDU",
        "segmentSize",
        "segmentCount",
        "maxSegmentsAccepted",
        "localMaxSegmentsAccepted",
        "localMaxApduLengthAccepted",
        "segmentsReceived",
        "retryCount",
        "segmentRetryCount",
        "sentAllSegments",
        "lastSequenceNumber",
        "initialSequenceNumber",
        "initialSegment",
        "actualWindowSize",
        "duplicateCount",
    )

    invokeID: Optional[int]
    _timer_handle: Optional[asyncio.Handle]

    segmentState: int
    segmentAPDU: Optional[APDU]
    segmentSize: Optional[int]
    segmentCount: Optional[int]

    retryCount: Optional[int]
    segmentRetryCount: Optional[int]
    sentAllSegments: Optional[bool]
    lastSequenceNumber: Optional[int]
    initialSequenceNumber: Optional[int]
    actualWindowSize: Optional[int]

    def __init__(
        self, sap: ApplicationServiceAccessPoint, pdu_address: Address
    ) -> None:
        """Common parts for client and server segmentation."""
        if _debug:
            SSM._debug("__init__ %r %r", sap, pdu_address)

        self.ssmSAP = sap  # service access point

        # save the address and get the device information
        self.pdu_address = pdu_address
        self.invokeID = None  # invoke ID
        self._timer_handle = None  # no timer scheduled
        self._timer_expired_request = None  # no timer expired action scheduled
        self._timer_expired_warned = False  # a failed timeout action was logged

        self.state = IDLE  # initial state
        self.segmentAPDU = None  # refers to request or response
        self.segmentSize = None  # how big the pieces are
        self.segmentCount = None

        self.retryCount = None
        self.segmentRetryCount = None
        self.sentAllSegments = None
        self.lastSequenceNumber = None
        self.initialSequenceNumber = None
        self.initialSegment = 0  # index of the segment at InitialSequenceNumber
        self.actualWindowSize = None
        self.duplicateCount = 0  # duplicate segments in this window

        # local device object provides these or SAP provides defaults, make
        # copies here so they are consistent throughout the transaction but
        # they could change from one transaction to the next
        self.numberOfApduRetries = getattr(
            sap.device_object, "numberOfApduRetries", sap.numberOfApduRetries
        )
        self.apduTimeout = getattr(sap.device_object, "apduTimeout", sap.apduTimeout)

        self.segmentationSupported = getattr(
            sap.device_object, "segmentationSupported", sap.segmentationSupported
        )
        self.segmentTimeout = getattr(
            sap.device_object, "apduSegmentTimeout", sap.segmentTimeout
        )

        # how long a receiver waits for the next segment, Twait_for_seg is
        # four times APDU_Segment_Timeout (135-2024 5.4.1)
        self.segmentWaitTimeout = 4 * self.segmentTimeout
        self.maxSegmentsAccepted = getattr(
            sap.device_object, "maxSegmentsAccepted", sap.maxSegmentsAccepted
        )

        # the number of segments this device accepts when it receives a
        # segmented message, kept separately because a server replaces
        # maxSegmentsAccepted with the value from the request.  A value
        # above 64 goes out in a request as "greater than 64" (Clause
        # 20.1.2.4), a server that sends more than this value is aborted.
        self.localMaxSegmentsAccepted = self.maxSegmentsAccepted
        self.segmentsReceived = 0
        self.maxApduLengthAccepted = getattr(
            sap.device_object, "maxApduLengthAccepted", sap.maxApduLengthAccepted
        )

        # the largest APDU this device accepts, kept separately for the same
        # reason, it bounds the size of a reassembled message
        self.localMaxApduLengthAccepted = self.maxApduLengthAccepted

    def start_timer(self, msecs: int) -> None:
        if _debug:
            SSM._debug("start_timer %r", msecs)

        # if this is set, cancel it
        if self._timer_handle:
            if _debug:
                SSM._debug("    - is scheduled")
            self._timer_handle.cancel()

        # schedule a call to self.timer_expired()
        loop = asyncio.get_event_loop()
        self._timer_handle = loop.call_later(msecs / 1000.0, self.timer_expired)
        if _debug:
            SSM._debug("    - timer handle: %r", self._timer_handle)

    def stop_timer(self) -> None:
        if _debug:
            SSM._debug("stop_timer")

        # if this is set, cancel it
        if self._timer_handle:
            if _debug:
                SSM._debug("    - is scheduled")
            self._timer_handle.cancel()
            self._timer_handle = None

        # cancel a pending timer expired action, unless that is what is
        # running now: a timeout handler that changes state ends up here and
        # must not cancel itself.  It stays referenced while it runs, a retry
        # can be waiting to send when the transaction is aborted.
        if self._timer_expired_request:
            loop = self._timer_expired_request.get_loop()
            if self._timer_expired_request is not asyncio.current_task(loop):
                self._timer_expired_request.cancel()
                self._timer_expired_request = None

    def restart_timer(self, msecs: int) -> None:
        if _debug:
            SSM._debug("restart_timer %r", msecs)

        # the current timer will be canceled if it is set
        self.start_timer(msecs)

    def timer_expired(self) -> None:
        """
        This function is called when the timer expires and must be overridden
        by a subclass.
        """
        raise NotImplementedError("timer_expired")

    def _start_timer_expired(self, fn: Callable[[], Any]) -> None:
        """
        Run the timeout handler fn() in a task.  A handler that is still
        running, a retry waiting to send, is canceled so there is only one.
        """
        previous = self._timer_expired_request
        if (previous is not None) and (not previous.done()):
            if _debug:
                SSM._debug("    - cancel the previous timeout handler")
            previous.cancel()

        self._timer_expired_request = asyncio.ensure_future(self._timer_expired(fn))

    async def _timer_expired(self, fn: Callable[[], Any]) -> None:
        """
        Run a timeout handler.  When its send fails, for example a retry
        through a link layer that is down, the transaction carries on and
        times out like any other, the first failure is logged as a warning
        rather than as an unhandled exception in the task, and the rest are
        debugging messages.
        """
        try:
            await fn()
        except asyncio.CancelledError:
            raise
        except Exception as err:
            if self._timer_expired_warned:
                if _debug:
                    SSM._debug("    - timeout handler failed: %r", err)
                return
            self._timer_expired_warned = True
            SSM._warning(
                "%s invoke ID %r to %s: %s failed: %r",
                self.__class__.__name__,
                self.invokeID,
                self.pdu_address,
                getattr(fn, "__name__", fn),
                err,
            )

    def set_state(self, newState, msecs: int = 0) -> None:
        """
        This function is called when the derived class wants to change state
        and optionally start a timer.
        """
        if _debug:
            SSM._debug(
                "set_state %r (%s) msecs=%r",
                newState,
                SSM.transactionLabels[newState],
                msecs,
            )

        # make sure we have a correct transition
        if (self.state == COMPLETED) or (self.state == ABORTED):
            err = RuntimeError(
                "invalid state transition from %s to %s"
                % (SSM.transactionLabels[self.state], SSM.transactionLabels[newState])
            )
            SSM._exception(err)
            raise err

        # stop any current timer
        self.stop_timer()

        # make the change
        self.state = newState

        # if another timer should be started, start it
        if msecs:
            self.start_timer(msecs)

    def set_segmentation_context(self, apdu: APDU) -> None:
        """This function is called to set the segmentation context."""
        if _debug:
            SSM._debug("set_segmentation_context %s", repr(apdu))

        # set the context
        self.segmentAPDU = apdu

    def get_segment(self, indx: int) -> APDU:
        """
        This function returns an APDU coorisponding to a particular
        segment of a confirmed request or complex ack.  The segmentAPDU
        is the context.
        """
        if _debug:
            SSM._debug("get_segment %r", indx)

        # check for no context
        if not self.segmentAPDU:
            raise RuntimeError("no segmentation context established")
        assert self.segmentCount is not None

        # check for invalid segment number
        if indx >= self.segmentCount:
            raise RuntimeError(
                "invalid segment number {0}, APDU has {1} segments".format(
                    indx, self.segmentCount
                )
            )

        if self.segmentAPDU.apduType == ConfirmedRequestPDU.pduType:
            if _debug:
                SSM._debug("    - confirmed request context")
            assert self.invokeID is not None

            segAPDU = ConfirmedRequestPDU(
                self.segmentAPDU.apduService, self.segmentAPDU.apduInvokeID
            )

            segAPDU.apduMaxSegs = encode_max_segments_accepted(self.maxSegmentsAccepted)
            segAPDU.apduMaxResp = encode_max_apdu_length_accepted(
                self.maxApduLengthAccepted
            )
            segAPDU.apduInvokeID = self.invokeID

            # segmented response accepted?
            segAPDU.apduSA = self.segmentationSupported in (
                Segmentation.segmentedReceive,
                Segmentation.segmentedBoth,
            )
            if _debug:
                SSM._debug("    - segmented response accepted: %r", segAPDU.apduSA)

        elif self.segmentAPDU.apduType == ComplexAckPDU.pduType:
            if _debug:
                SSM._debug("    - complex ack context")

            segAPDU = ComplexAckPDU(
                self.segmentAPDU.apduService, self.segmentAPDU.apduInvokeID
            )
        else:
            raise RuntimeError("invalid APDU type for segmentation context")

        # maintain the the user data reference
        segAPDU.pduUserData = self.segmentAPDU.pduUserData

        # make sure the destination is set
        segAPDU.pduDestination = self.pdu_address

        # segmented message?
        if self.segmentCount != 1:
            segAPDU.apduSeg = True
            segAPDU.apduMor = indx < (self.segmentCount - 1)  # more follows
            segAPDU.apduSeq = indx % 256  # sequence number

            # every segment carries the proposed window size, 135-2024
            # 5.4.2.3 FillWindow
            if _debug:
                SSM._debug(
                    "    - proposedWindowSize: %r", self.ssmSAP.proposedWindowSize
                )
            segAPDU.apduWin = self.ssmSAP.proposedWindowSize
        else:
            segAPDU.apduSeg = False
            segAPDU.apduMor = False

        # add the content
        assert self.segmentSize

        segment_data_size = self.segmentSize - self._get_seg_apdu_header_size(
            segAPDU, segAPDU.apduSeg
        )
        offset = indx * segment_data_size
        segAPDU.put_data(self.segmentAPDU.pduData[offset : offset + segment_data_size])

        # success
        return segAPDU

    def segment_limit_reached(self, apdu: APDU) -> bool:
        """
        True when this segment would not fit in the message being
        reassembled: the segments received so far already reach the number
        of segments this device accepts, or the data would grow past that
        many APDUs of the largest size this device accepts.  The size of
        each segment is not checked on its own because a client that does
        not know the size this device accepts may send larger segments.
        """
        max_segments = self.localMaxSegmentsAccepted
        if not max_segments:
            return False
        if self.segmentsReceived >= max_segments:
            return True

        max_apdu_length = self.localMaxApduLengthAccepted
        if not max_apdu_length:
            return False

        # segment zero starts the message, segmentAPDU is not the context yet
        received = len(self.segmentAPDU.pduData) if self.segmentsReceived else 0
        return received + len(apdu.pduData) > max_segments * max_apdu_length

    def append_segment(self, apdu: APDU) -> None:
        """
        This function appends the apdu content to the end of the current
        APDU being built.  The segmentAPDU is the context.
        """
        if _debug:
            SSM._debug("append_segment %r", apdu)

        # check for no context
        if not self.segmentAPDU:
            raise RuntimeError("no segmentation context established")

        # append the data
        self.segmentAPDU.put_data(apdu.pduData)

    def in_window(self, seqA: int, seqB: int) -> bool:
        if _debug:
            SSM._debug("in_window %r %r", seqA, seqB)
        assert self.actualWindowSize

        rslt = ((seqA - seqB + 256) % 256) < self.actualWindowSize
        if _debug:
            SSM._debug("    - rslt: %r", rslt)

        return rslt

    def duplicate_in_window(self, seqA: int) -> bool:
        """
        135-2024 5.4.2.2 DuplicateInWindow, the segment is one already
        received in the current incomplete window.
        """
        received_count = (self.lastSequenceNumber - self.initialSequenceNumber) % 256
        if received_count == 0:
            rslt = False
        else:
            rslt = ((seqA - self.initialSequenceNumber) % 256) <= received_count
        if _debug:
            SSM._debug("duplicate_in_window %r -> %r", seqA, rslt)

        return rslt

    def segment_not_in_order(self, seqA: int) -> Optional[SegmentAckPDU]:
        """
        A segment that is not the next one, 135-2024 5.4.4.4 and 5.4.5.2
        DuplicateSegmentReceived, TooManyDuplicateSegmentsReceived and
        SegmentReceivedOutOfOrder.  Returns the negative SegmentAck to send,
        or None when the duplicate is dropped silently.  The window starts
        again after LastSequenceNumber when a negative SegmentAck is sent.
        """
        if self.duplicate_in_window(seqA):
            # Ndup is ActualWindowSize (5.4.1)
            if self.duplicateCount < self.actualWindowSize:
                if _debug:
                    SSM._debug("    - duplicate segment %r", seqA)
                self.duplicateCount += 1
                return None
            if _debug:
                SSM._debug("    - too many duplicate segments")
        elif _debug:
            SSM._debug("    - segment %r received out of order", seqA)

        self.initialSequenceNumber = self.lastSequenceNumber
        self.duplicateCount = 0
        return SegmentAckPDU(
            True,
            isinstance(self, ServerSSM),
            self.invokeID,
            self.lastSequenceNumber,
            self.actualWindowSize,
        )

    async def fill_window(self, first_segment: int) -> None:
        """
        This function sends all of the packets necessary to fill out the
        segmentation window, 135-2024 5.4.2.3 FillWindow.  The window starts
        at the segment index, not the sequence number, which wraps at 256.
        """
        if _debug:
            SSM._debug("fill_window %r", first_segment)
        if _debug:
            SSM._debug("    - actualWindowSize: %r", self.actualWindowSize)
        assert self.actualWindowSize

        for ix in range(self.actualWindowSize):
            apdu = self.get_segment(first_segment + ix)

            # now continue downstream
            await self.ssmSAP.request(apdu)

            # check for no more follows
            if not apdu.apduMor:
                self.sentAllSegments = True
                break

    def _get_seg_apdu_header_size(
        self, apdu: APDU, using_segmentation: bool = False
    ) -> int:
        # Segmentation adds the sequence number and window size (2B) to every segment header.
        if isinstance(apdu, ConfirmedRequestPDU):
            # Unsegmented: PDU type, max segments/APDU, invoke ID, service choice.
            header_size = 6 if using_segmentation else 4
        elif isinstance(apdu, ComplexAckPDU):
            # Unsegmented: PDU type, invoke ID, service choice.
            header_size = 5 if using_segmentation else 3
        else:
            raise TypeError(f"Unsupported APDU Type: {type(apdu).__name__}")

        return header_size


#
#   ClientSSM - Client Segmentation State Machine
#


@bacpypes_debugging
class ClientSSM(SSM):
    _debug: Callable[..., None]

    def __init__(self, sap: ApplicationServiceAccessPoint, pdu_address) -> None:
        if _debug:
            ClientSSM._debug("__init__ %s %r", sap, pdu_address)
        SSM.__init__(self, sap, pdu_address)

        # initialize the retry count
        self.retryCount = 0

    def set_state(self, newState: int, timer: int = 0) -> None:
        """This function is called when the client wants to change state."""
        if _debug:
            ClientSSM._debug(
                "set_state %r (%s) timer=%r",
                newState,
                SSM.transactionLabels[newState],
                timer,
            )

        # do the regular state change
        SSM.set_state(self, newState, timer)

        # when completed or aborted, remove tracking
        if (newState == COMPLETED) or (newState == ABORTED):
            if _debug:
                ClientSSM._debug("    - remove from active transactions")
            self.ssmSAP.clientTransactions.remove(self)

    async def request(self, apdu: APDU) -> None:
        """This function is called by client transaction functions when it wants
        to send a message to the device."""
        if _debug:
            ClientSSM._debug("request %r", apdu)

        # make sure it has a good source and destination
        apdu.pduSource = None
        apdu.pduDestination = self.pdu_address

        # now continue downstream
        await self.ssmSAP.request(apdu)

    async def indication(self, apdu: APDU) -> None:
        """This function is called after the device has bound a new transaction
        and wants to start the process rolling."""
        if _debug:
            ClientSSM._debug("indication %r", apdu)

        # make sure we're getting confirmed requests
        if apdu.apduType != ConfirmedRequestPDU.pduType:
            raise RuntimeError("invalid APDU (1)")

        # save the request and set the segmentation context
        self.set_segmentation_context(apdu)

        # get information about the server we are going to talk to
        self.device_info = await self.ssmSAP.device_info_cache.get_device_info(
            self.pdu_address
        )
        if _debug:
            ClientSSM._debug("    - device_info: %r", self.device_info)

        # if the max apdu length of the server isn't known, assume that it
        # is the same size as our own and will be the segment size
        if (not self.device_info) or (
            self.device_info.max_apdu_length_accepted is None
        ):
            self.segmentSize = self.maxApduLengthAccepted

        # if the max npdu length of the server isn't known, assume that it
        # is the same as the max apdu length accepted
        elif self.device_info.max_npdu_length is None:
            self.segmentSize = self.device_info.max_apdu_length_accepted

        # the segment size is the minimum of the size of the largest packet
        # that can be delivered to the server and the largest it can accept
        else:
            self.segmentSize = min(
                self.device_info.max_npdu_length,
                self.device_info.max_apdu_length_accepted,
            )
        if _debug:
            ClientSSM._debug("    - segment size: %r", self.segmentSize)

        # save the invoke ID
        self.invokeID = apdu.apduInvokeID
        if _debug:
            ClientSSM._debug("    - invoke ID: %r", self.invokeID)

        # compute the segment count
        if not apdu.pduData:
            # always at least one segment
            self.segmentCount = 1
        else:
            # split into chunks, maybe need one more
            if len(apdu.pduData) <= (
                self.segmentSize - self._get_seg_apdu_header_size(apdu, False)
            ):
                self.segmentCount = 1
            else:
                segment_data_size = self.segmentSize - self._get_seg_apdu_header_size(
                    apdu, True
                )
                self.segmentCount, more = divmod(len(apdu.pduData), segment_data_size)
                if more:
                    self.segmentCount += 1
        if _debug:
            ClientSSM._debug("    - segment count: %r", self.segmentCount)

        # make sure we support segmented transmit if we need to
        if self.segmentCount > 1:
            if self.segmentationSupported not in (
                Segmentation.segmentedTransmit,
                Segmentation.segmentedBoth,
            ):
                if _debug:
                    ClientSSM._debug("    - local device can't send segmented requests")
                abort = self.abort(AbortReason.segmentationNotSupported)
                await self.response(abort)
                return

            if not self.device_info:
                if _debug:
                    ClientSSM._debug("    - no server info for segmentation support")

            elif self.device_info.segmentation_supported not in (
                Segmentation.segmentedReceive,
                Segmentation.segmentedBoth,
            ):
                if _debug:
                    ClientSSM._debug("    - server can't receive segmented requests")
                abort = self.abort(AbortReason.segmentationNotSupported)
                await self.response(abort)
                return

            # make sure we dont exceed the number of segments in our request
            # that the server said it was willing to accept
            if not self.device_info:
                if _debug:
                    ClientSSM._debug(
                        "    - no server info for maximum number of segments"
                    )

            elif not self.device_info.max_segments_accepted:
                if _debug:
                    ClientSSM._debug(
                        "    - server doesn't say maximum number of segments"
                    )

            elif self.segmentCount > self.device_info.max_segments_accepted:
                if _debug:
                    ClientSSM._debug("    - server can't receive enough segments")
                abort = self.abort(AbortReason.apduTooLong)
                await self.response(abort)
                return

        # send out the first segment (or the whole thing)
        if self.segmentCount == 1:
            # unsegmented
            self.sentAllSegments = True
            self.set_state(AWAIT_CONFIRMATION, self.apduTimeout)
        else:
            # segmented
            self.sentAllSegments = False
            self.segmentRetryCount = 0
            self.initialSequenceNumber = 0
            self.initialSegment = 0
            self.actualWindowSize = 1  # 135-2024 5.4.4.1 SendConfirmedSegmented
            self.set_state(SEGMENTED_REQUEST, self.segmentTimeout)

        # deliver to the device
        try:
            await self.request(self.get_segment(0))
        except CommuncationError as err:
            if _debug:
                ClientSSM._debug("    - communication error: %r", err)

            # the transaction ended while this was sending, aborted by
            # Application.close() or completed by a reply, and the
            # application already has its answer
            if self.state in (COMPLETED, ABORTED):
                if _debug:
                    ClientSSM._debug("    - transaction already ended")
                return

            # completed
            self.set_state(COMPLETED)

            # make this look like it came from the device
            error_pdu = Error(
                source=apdu.pduDestination,
                destination=None,
                service_choice=apdu.apduService,
                invoke_id=apdu.apduInvokeID,
                errorClass=err.errorClass,
                errorCode=err.errorCode,
            )
            if _debug:
                ClientSSM._debug("    - error_pdu: %r", error_pdu)

            # this has already been decoded, layer skipping :-(
            await ServiceAccessPoint.sap_response(self.ssmSAP, error_pdu)

    async def response(self, apdu):
        """This function is called by client transaction functions when they want
        to send a message to the application."""
        if _debug:
            ClientSSM._debug("response %r", apdu)

        # make sure it has a good source and destination
        apdu.pduSource = self.pdu_address
        apdu.pduDestination = None

        # send it to the application
        await self.ssmSAP.sap_response(apdu)

    async def confirmation(self, apdu):
        """This function is called by the device for all upstream messages related
        to the transaction."""
        if _debug:
            ClientSSM._debug("confirmation %r", apdu)

        if self.state == SEGMENTED_REQUEST:
            await self.segmented_request(apdu)
        elif self.state == AWAIT_CONFIRMATION:
            await self.await_confirmation(apdu)
        elif self.state == SEGMENTED_CONFIRMATION:
            await self.segmented_confirmation(apdu)
        else:
            raise RuntimeError("invalid state")

    def timer_expired(self):
        """
        This function is called when something has taken too long.
        """
        if _debug:
            ClientSSM._debug("timer_expired")

        fn: Callable[..., None] = None
        if self.state == SEGMENTED_REQUEST:
            fn = self.segmented_request_timeout
        elif self.state == AWAIT_CONFIRMATION:
            fn = self.await_confirmation_timeout
        elif self.state == SEGMENTED_CONFIRMATION:
            fn = self.segmented_confirmation_timeout
        elif self.state == COMPLETED:
            pass
        elif self.state == ABORTED:
            pass
        else:
            err = RuntimeError("invalid state")
            ClientSSM._exception("exception: %r", err)
            raise err

        if fn:
            self._start_timer_expired(fn)

    def abort(self, reason):
        """This function is called when the transaction should be aborted."""
        if _debug:
            ClientSSM._debug("abort %r", reason)

        # change the state to aborted
        self.set_state(ABORTED)

        # build an abort PDU to return
        abort_pdu = AbortPDU(False, self.invokeID, reason)

        # return it
        return abort_pdu

    async def segmented_request(self, apdu):
        """This function is called when the client is sending a segmented request
        and receives an apdu."""
        if _debug:
            ClientSSM._debug("segmented_request %r", apdu)

        # server is ready for the next segment
        if apdu.apduType == SegmentAckPDU.pduType:
            if _debug:
                ClientSSM._debug("    - segment ack")

            # duplicate ack received?  135-2024 5.4.4.2 DuplicateACK_Received,
            # the window size changes only with a new ack
            if not self.in_window(apdu.apduSeq, self.initialSequenceNumber):
                if _debug:
                    ClientSSM._debug("    - not in window")
                self.restart_timer(self.segmentTimeout)

            # final ack received?
            elif self.sentAllSegments:
                if _debug:
                    ClientSSM._debug("    - all done sending request")
                self.set_state(AWAIT_CONFIRMATION, self.apduTimeout)

            # more segments to send
            else:
                if _debug:
                    ClientSSM._debug("    - more segments to send")

                # 135-2024 5.4.4.2 NewACK_Received, the window moves past
                # the acked segment
                self.initialSegment += (
                    apdu.apduSeq + 1 - self.initialSequenceNumber
                ) % 256
                self.initialSequenceNumber = (apdu.apduSeq + 1) % 256
                self.actualWindowSize = apdu.apduWin
                self.segmentRetryCount = 0
                await self.fill_window(self.initialSegment)
                self.restart_timer(self.segmentTimeout)

        # simple ack
        elif apdu.apduType == SimpleAckPDU.pduType:
            if _debug:
                ClientSSM._debug("    - simple ack")

            if not self.sentAllSegments:
                abort = self.abort(AbortReason.invalidApduInThisState)
                await self.request(abort)  # send it to the device
                await self.response(abort)  # send it to the application
            else:
                self.set_state(COMPLETED)
                await self.response(apdu)

        elif apdu.apduType == ComplexAckPDU.pduType:
            if _debug:
                ClientSSM._debug("    - complex ack")

            if not self.sentAllSegments:
                abort = self.abort(AbortReason.invalidApduInThisState)
                await self.request(abort)  # send it to the device
                await self.response(abort)  # send it to the application

            elif not apdu.apduSeg:
                # ack is not segmented
                self.set_state(COMPLETED)
                await self.response(apdu)

            elif self.segmentationSupported not in (
                Segmentation.segmentedReceive,
                Segmentation.segmentedBoth,
            ):
                if _debug:
                    ClientSSM._debug(
                        "    - local device can't receive segmented messages"
                    )
                abort = self.abort(AbortReason.segmentationNotSupported)
                await self.request(abort)  # send it to the device
                await self.response(abort)  # send it to the application

            elif apdu.apduSeq != 0:
                if _debug:
                    ClientSSM._debug("    - first segment is not segment zero")
                abort = self.abort(AbortReason.invalidApduInThisState)
                await self.request(abort)  # send it to the device
                await self.response(abort)  # send it to the application

            elif apdu.apduWin == 0:
                if _debug:
                    ClientSSM._debug("    - proposed window size is zero")
                abort = self.abort(AbortReason.windowSizeOutOfRange)
                await self.request(abort)  # send it to the device
                await self.response(abort)  # send it to the application

            elif self.segment_limit_reached(apdu):
                if _debug:
                    ClientSSM._debug("    - first segment too large")
                abort = self.abort(AbortReason.bufferOverflow)
                await self.request(abort)  # send it to the device
                await self.response(abort)  # send it to the application

            else:
                # set the segmented response context
                self.set_segmentation_context(apdu)
                self.segmentsReceived = 1

                # minimum of what the server is proposing and this client
                # proposes, 135-2024 5.4.4.2 SegmentedComplexACK_Received
                self.actualWindowSize = min(
                    apdu.apduWin, self.ssmSAP.proposedWindowSize
                )
                self.lastSequenceNumber = 0
                self.initialSequenceNumber = 0
                self.duplicateCount = 0
                self.set_state(SEGMENTED_CONFIRMATION, self.segmentWaitTimeout)

                # send back a segment ack to let the server know we got segment 0
                segack = SegmentAckPDU(
                    0,
                    0,
                    self.invokeID,
                    self.initialSequenceNumber,
                    self.actualWindowSize,
                )
                await self.request(segack)

        # 135-2024 5.4.4.2 ErrorPDU_Received when all of the segments have
        # been sent, otherwise UnexpectedPDU_Received
        elif apdu.apduType == ErrorPDU.pduType:
            if _debug:
                ClientSSM._debug("    - error")

            if not self.sentAllSegments:
                abort = self.abort(AbortReason.invalidApduInThisState)
                await self.request(abort)  # send it to the device
                await self.response(abort)  # send it to the application
            else:
                self.set_state(COMPLETED)
                await self.response(apdu)

        # 135-2024 5.4.4.2 RejectPDU_Received
        elif apdu.apduType == RejectPDU.pduType:
            if _debug:
                ClientSSM._debug("    - reject")

            self.set_state(COMPLETED)
            await self.response(apdu)

        # 135-2024 5.4.4.2 AbortPDU_Received
        elif apdu.apduType == AbortPDU.pduType:
            if _debug:
                ClientSSM._debug("    - server aborted")

            self.set_state(ABORTED)
            await self.response(apdu)

        else:
            raise RuntimeError("invalid APDU (2)")

    async def segmented_request_timeout(self):
        if _debug:
            ClientSSM._debug("segmented_request_timeout")

        # try again
        if self.segmentRetryCount < self.numberOfApduRetries:
            if _debug:
                ClientSSM._debug("    - retry segmented request")

            self.segmentRetryCount += 1
            self.start_timer(self.segmentTimeout)

            # 135-2024 5.4.4.2 Timeout
            await self.fill_window(self.initialSegment)
        else:
            if _debug:
                ClientSSM._debug("    - abort, no response from the device")

            abort = self.abort(AbortReason.tsmTimeout)
            await self.response(abort)

    async def await_confirmation(self, apdu):
        if _debug:
            ClientSSM._debug("await_confirmation %r", apdu)

        if apdu.apduType == AbortPDU.pduType:
            if _debug:
                ClientSSM._debug("    - server aborted")

            self.set_state(ABORTED)
            await self.response(apdu)

        elif (
            (apdu.apduType == SimpleAckPDU.pduType)
            or (apdu.apduType == ErrorPDU.pduType)
            or (apdu.apduType == RejectPDU.pduType)
        ):
            if _debug:
                ClientSSM._debug("    - simple ack, error, or reject")

            self.set_state(COMPLETED)
            await self.response(apdu)

        elif apdu.apduType == ComplexAckPDU.pduType:
            if _debug:
                ClientSSM._debug("    - complex ack")

            # if the response is not segmented, we're done
            if not apdu.apduSeg:
                if _debug:
                    ClientSSM._debug("    - unsegmented")

                self.set_state(COMPLETED)
                await self.response(apdu)

            elif self.segmentationSupported not in (
                Segmentation.segmentedReceive,
                Segmentation.segmentedBoth,
            ):
                if _debug:
                    ClientSSM._debug(
                        "    - local device can't receive segmented messages"
                    )
                abort = self.abort(AbortReason.segmentationNotSupported)
                await self.request(abort)  # send it to the device
                await self.response(abort)  # send it to the application

            elif (apdu.apduSeq == 0) and (apdu.apduWin == 0):
                if _debug:
                    ClientSSM._debug("    - proposed window size is zero")
                abort = self.abort(AbortReason.windowSizeOutOfRange)
                await self.request(abort)  # send it to the device
                await self.response(abort)  # send it to the application

            elif (apdu.apduSeq == 0) and self.segment_limit_reached(apdu):
                if _debug:
                    ClientSSM._debug("    - first segment too large")
                abort = self.abort(AbortReason.bufferOverflow)
                await self.request(abort)  # send it to the device
                await self.response(abort)  # send it to the application

            elif apdu.apduSeq == 0:
                if _debug:
                    ClientSSM._debug("    - segmented response")

                # set the segmented response context
                self.set_segmentation_context(apdu)
                self.segmentsReceived = 1

                # minimum of what the server is proposing and this client
                # proposes, 135-2024 5.4.4.3 SegmentedComplexACK_Received
                self.actualWindowSize = min(
                    apdu.apduWin, self.ssmSAP.proposedWindowSize
                )
                self.lastSequenceNumber = 0
                self.initialSequenceNumber = 0
                self.duplicateCount = 0
                self.set_state(SEGMENTED_CONFIRMATION, self.segmentWaitTimeout)

                # send back a segment ack
                segack = SegmentAckPDU(
                    0,
                    0,
                    self.invokeID,
                    self.initialSequenceNumber,
                    self.actualWindowSize,
                )
                await self.request(segack)

            else:
                if _debug:
                    ClientSSM._debug("    - invalid APDU in this state")

                abort = self.abort(AbortReason.invalidApduInThisState)
                await self.request(abort)  # send it to the device
                await self.response(abort)  # send it to the application

        # 135-2024 5.4.4.3 SegmentACK_Received, discard it as a duplicate,
        # the RequestTimer keeps running
        elif apdu.apduType == SegmentAckPDU.pduType:
            if _debug:
                ClientSSM._debug("    - duplicate segment ack")

        else:
            raise RuntimeError("invalid APDU (3)")

    async def await_confirmation_timeout(self):
        if _debug:
            ClientSSM._debug("await_confirmation_timeout")

        if self.retryCount < self.numberOfApduRetries:
            if _debug:
                ClientSSM._debug(
                    "    - no response, try again (%d < %d)",
                    self.retryCount,
                    self.numberOfApduRetries,
                )
            self.retryCount += 1

            # start over like the request is coming from the application, but
            # keep the retry count, also when the send fails or has to wait
            await self.indication(self.segmentAPDU)
        else:
            if _debug:
                ClientSSM._debug("    - retry count exceeded")
            abort = self.abort(AbortReason.tsmTimeout)
            await self.response(abort)

    async def segmented_confirmation(self, apdu):
        if _debug:
            ClientSSM._debug("segmented_confirmation %r", apdu)

        # gracefully handle out of order SegmentAcks
        if apdu.apduType == SegmentAckPDU.pduType:
            if _debug:
                ClientSSM._debug("    - segment ack(!?)")
            # ignore
            return

        # 135-2024 5.4.4.4 AbortPDU_Received, tell the application
        if apdu.apduType == AbortPDU.pduType:
            if _debug:
                ClientSSM._debug("    - server aborted")

            self.set_state(ABORTED)
            await self.response(apdu)
            return

        # the only messages we should be getting are complex acks
        if apdu.apduType != ComplexAckPDU.pduType:
            if _debug:
                ClientSSM._debug("    - complex ack required")

            abort = self.abort(AbortReason.invalidApduInThisState)
            await self.request(abort)  # send it to the device
            await self.response(abort)  # send it to the application
            return

        # it must be segmented
        if not apdu.apduSeg:
            if _debug:
                ClientSSM._debug("    - must be segmented")

            abort = self.abort(AbortReason.invalidApduInThisState)
            await self.request(abort)  # send it to the device
            await self.response(abort)  # send it to the application
            return

        # not the next segment, maybe a negative segment ack
        if apdu.apduSeq != (self.lastSequenceNumber + 1) % 256:
            self.restart_timer(self.segmentWaitTimeout)
            segack = self.segment_not_in_order(apdu.apduSeq)
            if segack:
                await self.request(segack)
            return

        # more segments or data than this device accepts
        if self.segment_limit_reached(apdu):
            if _debug:
                ClientSSM._debug("    - too many segments or too much data")
            abort = self.abort(AbortReason.bufferOverflow)
            await self.request(abort)  # send it to the device
            await self.response(abort)  # send it to the application
            return

        # add the data
        self.append_segment(apdu)
        self.segmentsReceived += 1

        # update the sequence number
        self.lastSequenceNumber = (self.lastSequenceNumber + 1) % 256

        # last segment received
        if not apdu.apduMor:
            if _debug:
                ClientSSM._debug("    - no more follows")

            # send a final ack
            segack = SegmentAckPDU(
                0, 0, self.invokeID, self.lastSequenceNumber, self.actualWindowSize
            )
            await self.request(segack)

            self.set_state(COMPLETED)
            await self.response(self.segmentAPDU)

        elif apdu.apduSeq == (
            (self.initialSequenceNumber + self.actualWindowSize) % 256
        ):
            if _debug:
                ClientSSM._debug("    - last segment in the group")

            self.initialSequenceNumber = self.lastSequenceNumber
            self.duplicateCount = 0
            self.restart_timer(self.segmentWaitTimeout)
            segack = SegmentAckPDU(
                0, 0, self.invokeID, self.lastSequenceNumber, self.actualWindowSize
            )
            await self.request(segack)

        else:
            # wait for more segments
            if _debug:
                ClientSSM._debug("    - wait for more segments")

            self.restart_timer(self.segmentWaitTimeout)

    async def segmented_confirmation_timeout(self):
        if _debug:
            ClientSSM._debug("segmented_confirmation_timeout")

        abort = self.abort(AbortReason.tsmTimeout)
        await self.response(abort)


#
#   ServerSSM - Server Segmentation State Machine
#


@bacpypes_debugging
class ServerSSM(SSM):
    _debug: Callable[..., None]

    def __init__(self, sap, pdu_address):
        if _debug:
            ServerSSM._debug("__init__ %s %r", sap, pdu_address)
        SSM.__init__(self, sap, pdu_address)

    def set_state(self, newState, timer=0):
        """This function is called when the client wants to change state."""
        if _debug:
            ServerSSM._debug(
                "set_state %r (%s) timer=%r",
                newState,
                SSM.transactionLabels[newState],
                timer,
            )

        # do the regular state change
        SSM.set_state(self, newState, timer)

        # when completed or aborted, remove tracking
        if (newState == COMPLETED) or (newState == ABORTED):
            if _debug:
                ServerSSM._debug("    - remove from active transactions")
            self.ssmSAP.serverTransactions.remove(self)

    async def request(self, apdu):
        """This function is called by transaction functions to send
        to the application."""
        if _debug:
            ServerSSM._debug("request %r", apdu)

        # if this is an abort, no more decoding
        if isinstance(apdu, AbortPDU):
            pass
        else:
            # decode this now, the APDU is complete
            try:
                apdu = APCISequence.decode(apdu)
            except Exception as err:
                if _debug:
                    ServerSSM._debug("    - decoding error: %r", err)

                # 135-2024 18.9, a request that cannot be decoded is rejected
                # to the client and the application never sees it
                if isinstance(err, RejectException):
                    reason = err.rejectReason
                elif apdu.apduService not in confirmed_request_types:
                    reason = RejectReason.unrecognizedService
                else:
                    reason = RejectReason.invalidTag

                self.set_state(COMPLETED)
                await self.response(RejectPDU(self.invokeID, reason))
                return
            if _debug:
                ServerSSM._debug("    - apdu: %r", apdu)

        # make sure it has a good source and destination
        apdu.pduSource = self.pdu_address
        apdu.pduDestination = None

        # send it via the device
        await self.ssmSAP.sap_request(apdu)

    async def indication(self, apdu):
        """This function is called for each downstream packet related to
        the transaction."""
        if _debug:
            ServerSSM._debug("indication %r", apdu)

        if self.state == IDLE:
            await self.idle(apdu)
        elif self.state == SEGMENTED_REQUEST:
            await self.segmented_request(apdu)
        elif self.state == AWAIT_RESPONSE:
            await self.await_response(apdu)
        elif self.state == SEGMENTED_RESPONSE:
            await self.segmented_response(apdu)
        else:
            if _debug:
                ServerSSM._debug("    - invalid state")

    async def response(self, apdu):
        """This function is called by transaction functions when they want
        to send a message to the device."""
        if _debug:
            ServerSSM._debug("response %r", apdu)

        # make sure it has a good source and destination
        apdu.pduSource = None
        apdu.pduDestination = self.pdu_address

        # now continue downstream
        await self.ssmSAP.request(apdu)

    async def confirmation(self, apdu):
        """This function is called when the application has provided a response
        and needs it to be sent to the client."""
        if _debug:
            ServerSSM._debug("confirmation %r", apdu)

        # check to see we are in the correct state
        if self.state != AWAIT_RESPONSE:
            if _debug:
                ServerSSM._debug("    - warning: not expecting a response")

        # abort response
        if apdu.apduType == AbortPDU.pduType:
            if _debug:
                ServerSSM._debug("    - abort")

            self.set_state(ABORTED)

            # send the response to the device
            await self.response(apdu)
            return

        # simple response
        if (
            (apdu.apduType == SimpleAckPDU.pduType)
            or (apdu.apduType == ErrorPDU.pduType)
            or (apdu.apduType == RejectPDU.pduType)
        ):
            if _debug:
                ServerSSM._debug("    - simple ack, error, or reject")

            # transaction completed
            self.set_state(COMPLETED)

            # send the response to the device
            await self.response(apdu)
            return

        # complex ack
        if apdu.apduType == ComplexAckPDU.pduType:
            if _debug:
                ServerSSM._debug("    - complex ack")

            # save the response and set the segmentation context
            self.set_segmentation_context(apdu)

            # the segment size is the minimum of the size of the largest packet
            # that can be delivered to the client and the largest it can accept
            if (not self.device_info) or (self.device_info.max_npdu_length is None):
                self.segmentSize = self.maxApduLengthAccepted
            else:
                self.segmentSize = min(
                    self.device_info.max_npdu_length, self.maxApduLengthAccepted
                )
            if _debug:
                ServerSSM._debug("    - segment size: %r", self.segmentSize)

            # compute the segment count
            if not apdu.pduData:
                # always at least one segment
                self.segmentCount = 1
            else:
                # split into chunks, maybe need one more
                if len(apdu.pduData) <= (
                    self.segmentSize - self._get_seg_apdu_header_size(apdu, False)
                ):
                    self.segmentCount = 1
                else:
                    segment_data_size = (
                        self.segmentSize - self._get_seg_apdu_header_size(apdu, True)
                    )
                    self.segmentCount, more = divmod(
                        len(apdu.pduData), segment_data_size
                    )
                    if more:
                        self.segmentCount += 1
            if _debug:
                ServerSSM._debug("    - segment count: %r", self.segmentCount)

            # make sure we support segmented transmit if we need to
            if self.segmentCount > 1:
                if _debug:
                    ServerSSM._debug(
                        "    - segmentation required, %d segments", self.segmentCount
                    )

                # make sure we support segmented transmit
                if self.segmentationSupported not in (
                    Segmentation.segmentedTransmit,
                    Segmentation.segmentedBoth,
                ):
                    if _debug:
                        ServerSSM._debug("    - server can't send segmented responses")
                    abort = self.abort(AbortReason.segmentationNotSupported)
                    await self.response(abort)
                    return

                # make sure client supports segmented receive
                if not self.segmented_response_accepted:
                    if _debug:
                        ServerSSM._debug(
                            "    - client can't receive segmented responses"
                        )
                    abort = self.abort(AbortReason.segmentationNotSupported)
                    await self.response(abort)
                    return

                # make sure we dont exceed the number of segments in our response
                # that the client said it was willing to accept in the request,
                # 135-2024 5.4.5.3 CannotSendSegmentedComplexACK case (c)
                if (self.maxSegmentsAccepted is not None) and (
                    self.segmentCount > self.maxSegmentsAccepted
                ):
                    if _debug:
                        ServerSSM._debug("    - client can't receive enough segments")
                    abort = self.abort(AbortReason.bufferOverflow)
                    await self.response(abort)
                    return

            # initialize the state, 135-2024 5.4.5.3 SendSegmentedComplexACK
            self.segmentRetryCount = 0
            self.initialSequenceNumber = 0
            self.initialSegment = 0
            self.actualWindowSize = 1

            # send out the first segment (or the whole thing).  Change the
            # state before sending: the transaction can be aborted, by
            # Application.close() for example, while the send is waiting.
            if self.segmentCount == 1:
                apdu.apduSeg = False
                apdu.apduMor = False

                self.set_state(COMPLETED)
                await self.response(apdu)
            else:
                self.set_state(SEGMENTED_RESPONSE, self.segmentTimeout)
                await self.response(self.get_segment(0))

        else:
            raise RuntimeError("invalid APDU (4)")

    def timer_expired(self):
        """
        This function is called when the client has failed to send all of the
        segments of a segmented request, the application has taken too long to
        complete the request, or the client failed to ack the segments of a
        segmented response.
        """
        if _debug:
            ServerSSM._debug("timer_expired")

        fn: Callable[..., None] = None
        if self.state == SEGMENTED_REQUEST:
            fn = self.segmented_request_timeout
        elif self.state == AWAIT_RESPONSE:
            fn = self.await_response_timeout
        elif self.state == SEGMENTED_RESPONSE:
            fn = self.segmented_response_timeout
        elif self.state == COMPLETED:
            pass
        elif self.state == ABORTED:
            pass
        else:
            if _debug:
                ServerSSM._debug("invalid state")
            raise RuntimeError("invalid state")

        if fn:
            self._start_timer_expired(fn)

    def reply_timeout(self) -> int:
        """
        How long the application has to answer a request, the device's
        APDU_Timeout (Tout in 135-2024 5.4.5.3) unless the access point's
        applicationTimeout overrides it.
        """
        if self.ssmSAP.applicationTimeout is not None:
            return self.ssmSAP.applicationTimeout
        return self.apduTimeout

    def abort(self, reason):
        """This function is called when the application would like to abort the
        transaction.  There is no notification back to the application."""
        if _debug:
            ServerSSM._debug("abort %r", reason)

        # change the state to aborted
        self.set_state(ABORTED)

        # return an abort APDU
        return AbortPDU(True, self.invokeID, reason)

    async def idle(self, apdu):
        if _debug:
            ServerSSM._debug("idle %r", apdu)

        # make sure we're getting confirmed requests
        if not isinstance(apdu, ConfirmedRequestPDU):
            raise RuntimeError("invalid APDU (5)")

        # save the invoke ID
        self.invokeID = apdu.apduInvokeID
        if _debug:
            ServerSSM._debug("    - invoke ID: %r", self.invokeID)

        # get the info about the client
        self.device_info = await self.ssmSAP.device_info_cache.get_device_info(
            self.pdu_address
        )
        if _debug:
            ServerSSM._debug("    - device_info: %r", self.device_info)

        # remember if the client accepts segmented responses
        self.segmented_response_accepted = apdu.apduSA

        # if there is a cache record, check to see if it needs to be updated
        if apdu.apduSA and self.device_info:
            if self.device_info.segmentation_supported == Segmentation.noSegmentation:
                if _debug:
                    ServerSSM._debug("    - client actually supports segmented receive")
                self.device_info.segmentation_supported = Segmentation.segmentedReceive

                if _debug:
                    ServerSSM._debug("    - tell the cache the info has been updated")
                await self.ssmSAP.device_info_cache.update_device_info(self.device_info)

            elif (
                self.device_info.segmentation_supported
                == Segmentation.segmentedTransmit
            ):
                if _debug:
                    ServerSSM._debug(
                        "    - client actually supports both segmented transmit and receive"
                    )
                self.device_info.segmentation_supported = Segmentation.segmentedBoth

                if _debug:
                    ServerSSM._debug("    - tell the cache the info has been updated")
                await self.ssmSAP.device_info_cache.update_device_info(self.device_info)

            elif (
                self.device_info.segmentation_supported == Segmentation.segmentedReceive
            ):
                pass

            elif self.device_info.segmentation_supported == Segmentation.segmentedBoth:
                pass

            else:
                raise RuntimeError("invalid segmentation supported in device info")

        # decode the maximum that the client can receive in one APDU, and if
        # there is a value in the device information then use that one because
        # it came from reading device object property value or from an I-Am
        # message that was received
        self.maxApduLengthAccepted = decode_max_apdu_length_accepted(apdu.apduMaxResp)
        if self.device_info and self.device_info.max_apdu_length_accepted is not None:
            if self.device_info.max_apdu_length_accepted < self.maxApduLengthAccepted:
                if _debug:
                    ServerSSM._debug("    - apduMaxResp encoding error")
            else:
                self.maxApduLengthAccepted = self.device_info.max_apdu_length_accepted
        if _debug:
            ServerSSM._debug(
                "    - maxApduLengthAccepted: %r", self.maxApduLengthAccepted
            )

        # save the number of segments the client is willing to accept in the ack,
        # if this is None then the value is unknown or more than 64
        self.maxSegmentsAccepted = decode_max_segments_accepted(apdu.apduMaxSegs)

        # unsegmented request
        if not apdu.apduSeg:
            self.set_state(AWAIT_RESPONSE, self.reply_timeout())
            await self.request(apdu)
            return

        # make sure we support segmented requests
        if self.segmentationSupported not in (
            Segmentation.segmentedReceive,
            Segmentation.segmentedBoth,
        ):
            abort = self.abort(AbortReason.segmentationNotSupported)
            await self.response(abort)
            return

        # a segmented request starts with segment zero, anything else is a
        # segment of a request that is not (or no longer) being reassembled
        if apdu.apduSeq != 0:
            if _debug:
                ServerSSM._debug("    - first segment is not segment zero")
            abort = self.abort(AbortReason.invalidApduInThisState)
            await self.response(abort)  # send it to the device
            return

        # the proposed window size must be in the range 1 to 127
        if not (1 <= apdu.apduWin <= 127):
            if _debug:
                ServerSSM._debug("    - window size out of range")
            abort = self.abort(AbortReason.windowSizeOutOfRange)
            await self.response(abort)  # send it to the device
            return

        # more data than this device accepts
        if self.segment_limit_reached(apdu):
            if _debug:
                ServerSSM._debug("    - first segment too large")
            abort = self.abort(AbortReason.bufferOverflow)
            await self.response(abort)  # send it to the device
            return

        # save the request and set the segmentation context
        self.set_segmentation_context(apdu)
        self.segmentsReceived = 1

        # the window size is the minimum of what I would propose and what the
        # device has proposed
        self.actualWindowSize = min(apdu.apduWin, self.ssmSAP.proposedWindowSize)
        if _debug:
            ServerSSM._debug(
                "    - actualWindowSize? min(%r, %r) -> %r",
                apdu.apduWin,
                self.ssmSAP.proposedWindowSize,
                self.actualWindowSize,
            )

        # initialize the state
        self.lastSequenceNumber = 0
        self.initialSequenceNumber = 0
        self.duplicateCount = 0
        self.set_state(SEGMENTED_REQUEST, self.segmentWaitTimeout)

        # send back a segment ack
        segack = SegmentAckPDU(
            0, 1, self.invokeID, self.initialSequenceNumber, self.actualWindowSize
        )
        if _debug:
            ServerSSM._debug("    - segAck: %r", segack)

        await self.response(segack)

    async def segmented_request(self, apdu):
        if _debug:
            ServerSSM._debug("segmented_request %r", apdu)

        # 135-2024 5.4.5.2 AbortPDU_Received, the client is giving up
        if apdu.apduType == AbortPDU.pduType:
            if _debug:
                ServerSSM._debug("    - client aborting this request")
            self.set_state(ABORTED)
            return

        # 135-2024 5.4.5.2 UnexpectedPDU_Received, the only messages we
        # should be getting are segments of the request, abort to the client
        # only, the application has not seen the request
        elif (apdu.apduType != ConfirmedRequestPDU.pduType) or (not apdu.apduSeg):
            if _debug:
                ServerSSM._debug("    - unexpected PDU")
            abort = self.abort(AbortReason.invalidApduInThisState)
            await self.response(abort)  # send it to the device
            return

        # not the next segment, maybe a negative segment ack
        if apdu.apduSeq != (self.lastSequenceNumber + 1) % 256:
            self.restart_timer(self.segmentWaitTimeout)
            segack = self.segment_not_in_order(apdu.apduSeq)
            if segack:
                await self.response(segack)
            return

        # more segments or data than this device accepts
        if self.segment_limit_reached(apdu):
            if _debug:
                ServerSSM._debug("    - too many segments or too much data")
            abort = self.abort(AbortReason.bufferOverflow)
            await self.response(abort)  # send it to the device
            return

        # add the data
        self.append_segment(apdu)
        self.segmentsReceived += 1

        # update the sequence number
        self.lastSequenceNumber = (self.lastSequenceNumber + 1) % 256

        # last segment?
        if not apdu.apduMor:
            if _debug:
                ServerSSM._debug("    - no more follows")

            # send back a final segment ack
            segack = SegmentAckPDU(
                0, 1, self.invokeID, self.lastSequenceNumber, self.actualWindowSize
            )
            await self.response(segack)

            # forward the whole thing to the application
            self.set_state(AWAIT_RESPONSE, self.reply_timeout())
            await self.request(self.segmentAPDU)

        elif apdu.apduSeq == (
            (self.initialSequenceNumber + self.actualWindowSize) % 256
        ):
            if _debug:
                ServerSSM._debug("    - last segment in the group")

            self.initialSequenceNumber = self.lastSequenceNumber
            self.duplicateCount = 0
            self.restart_timer(self.segmentWaitTimeout)

            # send back a segment ack
            segack = SegmentAckPDU(
                0, 1, self.invokeID, self.lastSequenceNumber, self.actualWindowSize
            )
            await self.response(segack)

        else:
            # wait for more segments
            if _debug:
                ServerSSM._debug("    - wait for more segments")

            self.restart_timer(self.segmentWaitTimeout)

    async def segmented_request_timeout(self):
        if _debug:
            ServerSSM._debug("segmented_request_timeout")

        # give up
        self.set_state(ABORTED)

    async def await_response(self, apdu):
        if _debug:
            ServerSSM._debug("await_response %r", apdu)

        if isinstance(apdu, ConfirmedRequestPDU):
            # 135-2024 5.4.5.3 DuplicateSegmentReceived, ack it again, the
            # client may have lost the final segment ack
            if apdu.apduSeg and (self.lastSequenceNumber is not None):
                if _debug:
                    ServerSSM._debug("    - duplicate segment")
                segack = SegmentAckPDU(
                    0, 1, self.invokeID, self.lastSequenceNumber, self.actualWindowSize
                )
                await self.response(segack)

            # 135-2024 5.4.5.3 DuplicateRequestReceived, discard it, a segment
            # of a request that was not segmented is discarded too
            elif _debug:
                ServerSSM._debug("    - client is trying this request again")

        elif isinstance(apdu, AbortPDU):
            if _debug:
                ServerSSM._debug("    - client aborting this request")

            # forward abort to the application
            self.set_state(ABORTED)
            await self.request(apdu)

        elif isinstance(apdu, SegmentAckPDU):
            if _debug:
                ServerSSM._debug("    - unexpected segment ack")

            # 135-2024 5.4.5.3 UnexpectedPDU_Received, abort to the client
            # and tell the application
            abort = self.abort(AbortReason.invalidApduInThisState)
            await self.response(abort)
            await self.request(abort)

        else:
            raise RuntimeError("invalid APDU (6)")

    async def await_response_timeout(self):
        """This function is called when the application has taken too long
        to respond to a clients request, 135-2024 5.4.5.3 Timeout, abort the
        request to the client and tell the application."""
        if _debug:
            ServerSSM._debug("await_response_timeout")

        abort = self.abort(AbortReason.applicationExceededReplyTime)
        await self.response(abort)
        await self.request(abort)

    async def segmented_response(self, apdu):
        if _debug:
            ServerSSM._debug("segmented_response %r", apdu)

        # client is ready for the next segment
        if apdu.apduType == SegmentAckPDU.pduType:
            if _debug:
                ServerSSM._debug("    - segment ack")

            # duplicate ack received?  135-2024 5.4.5.4 DuplicateACK_Received,
            # the window size changes only with a new ack
            if not self.in_window(apdu.apduSeq, self.initialSequenceNumber):
                if _debug:
                    ServerSSM._debug("    - not in window")
                self.restart_timer(self.segmentTimeout)

            # final ack received?
            elif self.sentAllSegments:
                if _debug:
                    ServerSSM._debug("    - all done sending response")
                self.set_state(COMPLETED)

            else:
                if _debug:
                    ServerSSM._debug("    - more segments to send")

                # 135-2024 5.4.5.4 NewACK_Received, the window moves past
                # the acked segment
                self.initialSegment += (
                    apdu.apduSeq + 1 - self.initialSequenceNumber
                ) % 256
                self.initialSequenceNumber = (apdu.apduSeq + 1) % 256
                self.actualWindowSize = apdu.apduWin
                self.segmentRetryCount = 0
                await self.fill_window(self.initialSegment)
                self.restart_timer(self.segmentTimeout)

        # 135-2024 5.4.5.4 AbortPDU_Received, tell the application
        elif apdu.apduType == AbortPDU.pduType:
            if _debug:
                ServerSSM._debug("    - client aborting this response")
            self.set_state(ABORTED)
            await self.request(apdu)

        # 135-2024 5.4.5.4 UnexpectedPDU_Received, abort to the client only
        elif apdu.apduType == ConfirmedRequestPDU.pduType:
            if _debug:
                ServerSSM._debug("    - unexpected confirmed request")

            abort = self.abort(AbortReason.invalidApduInThisState)
            await self.response(abort)

        else:
            raise RuntimeError("invalid APDU (7)")

    async def segmented_response_timeout(self):
        if _debug:
            ServerSSM._debug("segmented_response_timeout")

        # try again
        if self.segmentRetryCount < self.numberOfApduRetries:
            self.segmentRetryCount += 1
            self.start_timer(self.segmentTimeout)

            # 135-2024 5.4.5.4 Timeout
            await self.fill_window(self.initialSegment)
        else:
            # give up
            self.set_state(ABORTED)


#
#   ApplicationServiceAccessPoint
#


@bacpypes_debugging
class ApplicationServiceAccessPoint(Client[PDU], ServiceAccessPoint):
    _debug: Callable[..., None]

    clientTransactions: List[ClientSSM]
    serverTransactions: List[ServerSSM]

    def __init__(
        self, device_object=None, device_info_cache=None, sap=None, cid=None
    ) -> None:
        if _debug:
            ApplicationServiceAccessPoint._debug(
                "__init__ device_object=%r device_info_cache=%r sap=%r cid=%r",
                device_object,
                device_info_cache,
                sap,
                cid,
            )

        # basic initialization
        Client.__init__(self, cid)
        ServiceAccessPoint.__init__(self, sap)

        # save a reference to the device object for segmentation settings
        # (used only when the bound application has none, see the
        # device_object property) and the device information cache for
        # peer settings
        self._device_object = device_object
        self.device_info_cache = device_info_cache

        # running state machines
        self.clientTransactions = []
        self.serverTransactions = []

        # confirmed request defaults
        self.numberOfApduRetries = 3
        self.apduTimeout = 3000
        self.maxApduLengthAccepted = 1024

        # segmentation defaults
        self.segmentationSupported = Segmentation.noSegmentation
        self.segmentTimeout = 1500
        self.maxSegmentsAccepted = 2
        self.proposedWindowSize = 2

        # device communication control
        self.dccEnableDisable = "enable"

        # how long the state machine is willing to wait for the application
        # layer to form a response and send it, None for the device's
        # APDU_Timeout (135-2024 5.4.5.3)
        self.applicationTimeout = None

        # the number of segmented requests that can be received at the same
        # time, overall and from one client, each holds up to
        # Max_Segments_Accepted APDUs.  The first segment of a new one beyond
        # either limit is aborted with out-of-resources, None or 0 for no
        # limit.  Unsegmented requests are not limited, they are one APDU
        # and most are answered as soon as they arrive.
        self.maxSegmentedRequests = 256
        self.maxSegmentedRequestsPerPeer = 64

    @property
    def device_object(self):
        """
        The local device object that provides the segmentation and
        transaction settings.  The device object of the bound application
        (the service element) is preferred so the settings used in
        transactions always match what the application advertises in
        I-Am, regardless of the order the stack was built in.  The device
        object given to the constructor is the fallback, and when neither
        is available the SSMs use the defaults of this SAP.
        """
        device_object = getattr(self.serviceElement, "device_object", None)
        if device_object is None:
            device_object = self._device_object
        return device_object

    @device_object.setter
    def device_object(self, device_object) -> None:
        self._device_object = device_object

    async def request(self, apdu: APDU) -> None:
        """
        Packets going down the stack are APDUs but to be delivered to the
        network layer they need to be encoded as generic PDUs first.
        """
        if _debug:
            ApplicationServiceAccessPoint._debug("request %r", apdu)

        # APDU needs to be encoded first
        pdu: PDU = apdu.encode()
        if _debug:
            ApplicationServiceAccessPoint._debug("    - pdu: %r", pdu)

        # now it can go
        await Client.request(self, pdu)

    async def abort_no_transaction(self, apdu: APDU, server: bool) -> None:
        """
        Abort a PDU that shows the peer has an active transaction that does
        not match one here, so the peer stops retrying (135-2024 5.4.4.1
        UnexpectedSegmentInfoReceived and 5.4.5.1 UnexpectedPDU_Received).
        """
        if _debug:
            ApplicationServiceAccessPoint._debug(
                "abort_no_transaction %r %r", apdu, server
            )

        abort = AbortPDU(server, apdu.apduInvokeID, AbortReason.invalidApduInThisState)
        abort.pduDestination = apdu.pduSource
        await self.request(abort)

    def abort_transactions(self) -> None:
        """
        Abort the client and server transactions that are still running and
        stop their timers.  Neither the peers nor the application are told.
        """
        if _debug:
            ApplicationServiceAccessPoint._debug("abort_transactions")

        # an aborted transaction removes itself from its list
        for tr in self.clientTransactions + self.serverTransactions:
            tr.abort(AbortReason.other)

    async def confirmation(self, pdu: PDU) -> None:
        """
        Packets coming up the stack are PDUs.  First decode them as one
        of the generic APDUs.  If it is an unconfirmed request deliver it
        directly to the application, otherwise it may associated with an
        existing client or server segmentation state machine, or if it is
        a new incoming request, make a new ServerSSM to track it.
        """
        if _debug:
            ApplicationServiceAccessPoint._debug("confirmation %r", pdu)

        # decode it as an APDU
        apdu = APDU.decode(pdu)
        if _debug:
            ApplicationServiceAccessPoint._debug("    - apdu: %r", apdu)

        # check device communication control
        if self.dccEnableDisable == "enable":
            if _debug:
                ApplicationServiceAccessPoint._debug("    - communications enabled")
        elif self.dccEnableDisable == "disable":
            if (pdu.apduType == 0) and (pdu.apduService == 17):
                if _debug:
                    ApplicationServiceAccessPoint._debug(
                        "    - continue with DCC request"
                    )
            elif (pdu.apduType == 0) and (pdu.apduService == 20):
                if _debug:
                    ApplicationServiceAccessPoint._debug(
                        "    - continue with reinitialize device"
                    )
            elif (pdu.apduType == 1) and (pdu.apduService == 7):
                if _debug:
                    ApplicationServiceAccessPoint._debug("    - continue with Who-Has")
            elif (pdu.apduType == 1) and (pdu.apduService == 8):
                if _debug:
                    ApplicationServiceAccessPoint._debug("    - continue with Who-Is")
            else:
                if _debug:
                    ApplicationServiceAccessPoint._debug(
                        "    - not a Who-Has or Who-Is, dropped"
                    )
                return
        elif self.dccEnableDisable == "disableInitiation":
            if _debug:
                ApplicationServiceAccessPoint._debug("    - initiation disabled")

        # confirmed requests need a ServerSSM
        if isinstance(apdu, ConfirmedRequestPDU):
            # 135-2024 5.4.5.1 ConfirmedBroadcastReceived, ignore it
            if apdu.pduDestination and apdu.pduDestination.addrType in (
                Address.localBroadcastAddr,
                Address.remoteBroadcastAddr,
                Address.globalBroadcastAddr,
            ):
                if _debug:
                    ApplicationServiceAccessPoint._debug(
                        "    - confirmed request sent to a broadcast address"
                    )
                return

            # find duplicates of this request and count the transactions
            # that are still receiving their request, overall and with this
            # client, IDLE ones have not decided yet
            receiving = peer_receiving = 0
            for tr in self.serverTransactions:
                if (apdu.apduInvokeID == tr.invokeID) and (
                    apdu.pduSource == tr.pdu_address
                ):
                    break
                if tr.state in (IDLE, SEGMENTED_REQUEST):
                    receiving += 1
                    if apdu.pduSource == tr.pdu_address:
                        peer_receiving += 1
            else:
                # too many segmented requests, overall or from this client
                if apdu.apduSeg and (
                    (
                        self.maxSegmentedRequests
                        and receiving >= self.maxSegmentedRequests
                    )
                    or (
                        self.maxSegmentedRequestsPerPeer
                        and peer_receiving >= self.maxSegmentedRequestsPerPeer
                    )
                ):
                    if _debug:
                        ApplicationServiceAccessPoint._debug(
                            "    - too many segmented requests: %r, %r",
                            receiving,
                            peer_receiving,
                        )
                    abort = AbortPDU(
                        True, apdu.apduInvokeID, AbortReason.outOfResources
                    )
                    abort.pduDestination = apdu.pduSource
                    await self.request(abort)
                    return

                # build a server transaction
                tr = ServerSSM(self, apdu.pduSource)

                # add it to our transactions to track it
                self.serverTransactions.append(tr)

            # let it run with the apdu
            await tr.indication(apdu)

        elif isinstance(apdu, UnconfirmedRequestPDU):
            # decode this now, the APDU is complete
            try:
                apdu = APCISequence.decode(apdu)
                if _debug:
                    ApplicationServiceAccessPoint._debug("    - apdu: %r", apdu)
            except Exception as err:
                if _debug:
                    ApplicationServiceAccessPoint._debug(
                        "    - decoding error: %r", err
                    )
                return

            # deliver directly to the application
            await self.sap_request(apdu)

        elif (
            isinstance(apdu, SimpleAckPDU)
            or isinstance(apdu, ComplexAckPDU)
            or isinstance(apdu, ErrorPDU)
            or isinstance(apdu, RejectPDU)
        ):
            # find the client transaction this is acking
            for tr in self.clientTransactions:
                if (apdu.apduInvokeID == tr.invokeID) and (
                    apdu.pduSource == tr.pdu_address
                ):
                    break
            else:
                # a segment of a response means the server is still sending
                if isinstance(apdu, ComplexAckPDU) and apdu.apduSeg:
                    await self.abort_no_transaction(apdu, False)
                return

            # send the packet on to the transaction
            await tr.confirmation(apdu)

        elif isinstance(apdu, AbortPDU):
            # find the transaction being aborted
            if apdu.apduSrv:
                for tr in self.clientTransactions:
                    if (apdu.apduInvokeID == tr.invokeID) and (
                        apdu.pduSource == tr.pdu_address
                    ):
                        break
                else:
                    return

                # send the packet on to the transaction
                await tr.confirmation(apdu)
            else:
                for tr in self.serverTransactions:
                    if (apdu.apduInvokeID == tr.invokeID) and (
                        apdu.pduSource == tr.pdu_address
                    ):
                        break
                else:
                    return

                # send the packet on to the transaction
                await tr.indication(apdu)

        elif isinstance(apdu, SegmentAckPDU):
            # find the transaction being acked
            if apdu.apduSrv:
                for tr in self.clientTransactions:
                    if (apdu.apduInvokeID == tr.invokeID) and (
                        apdu.pduSource == tr.pdu_address
                    ):
                        break
                else:
                    await self.abort_no_transaction(apdu, False)
                    return

                # send the packet on to the transaction
                await tr.confirmation(apdu)
            else:
                for tr in self.serverTransactions:
                    if (apdu.apduInvokeID == tr.invokeID) and (
                        apdu.pduSource == tr.pdu_address
                    ):
                        break
                else:
                    await self.abort_no_transaction(apdu, True)
                    return

                # send the packet on to the transaction
                await tr.indication(apdu)

        else:
            raise RuntimeError("invalid APDU (8): {type(apdu)}")

    async def sap_indication(self, apdu: APDU) -> None:
        """
        This function is called when the application is requesting a new
        transaction as a client.
        """
        if _debug:
            ApplicationServiceAccessPoint._debug("sap_indication %r", apdu)

        # check device communication control
        if self.dccEnableDisable == "enable":
            if _debug:
                ApplicationServiceAccessPoint._debug("    - communications enabled")

        elif self.dccEnableDisable == "disable":
            if _debug:
                ApplicationServiceAccessPoint._debug("    - communications disabled")
            return

        elif self.dccEnableDisable == "disableInitiation":
            if _debug:
                ApplicationServiceAccessPoint._debug("    - initiation disabled")

            if (apdu.apduType == 1) and (apdu.apduService == 0):
                if _debug:
                    ApplicationServiceAccessPoint._debug("    - continue with I-Am")
            else:
                if _debug:
                    ApplicationServiceAccessPoint._debug("    - not an I-Am")
                return

        # if this is a complex message, encode it as a generic
        # version before passing it to the ClientSSM
        if isinstance(apdu, APCISequence):
            apdu = apdu.encode()
            if _debug:
                ApplicationServiceAccessPoint._debug("    - encoded apdu: %r", apdu)

        if isinstance(apdu, UnconfirmedRequestPDU):
            # no need for a state machine, deliver to the device
            try:
                await self.request(apdu)
            except CommuncationError as err:
                if _debug:
                    ApplicationServiceAccessPoint._debug("    - error ignored: %r", err)

        elif isinstance(apdu, ConfirmedRequestPDU):
            # warning for bogus requests
            if (apdu.pduDestination.addrType != Address.localStationAddr) and (
                apdu.pduDestination.addrType != Address.remoteStationAddr
            ):
                ApplicationServiceAccessPoint._warning(
                    "%s is not a local or remote station", apdu.pduDestination
                )

            # create a client transaction state machine
            tr = ClientSSM(self, apdu.pduDestination)
            if _debug:
                ApplicationServiceAccessPoint._debug(
                    "    - client segmentation state machine: %r", tr
                )

            # add it to our transactions to track it
            self.clientTransactions.append(tr)

            # let it run
            await tr.indication(apdu)

        else:
            raise RuntimeError("invalid APDU (9): {type(apdu)}")

    async def sap_response(self, apdu: APDU) -> None:
        """
        This function is called when the state machine has finished with
        a transaction and is sending the results back to the client.
        """
        if _debug:
            ApplicationServiceAccessPoint._debug("sap_response %r", apdu)

        if isinstance(apdu, SimpleAckPDU):
            xpdu = apdu

        elif isinstance(
            apdu, (UnconfirmedRequestPDU, ConfirmedRequestPDU, ComplexAckPDU, ErrorPDU)
        ):
            # if this is a complex type, decode it first
            try:
                xpdu = APCISequence.decode(apdu)
            except Exception as err:
                # might be lots of other decoding errors
                if _debug:
                    ApplicationServiceAccessPoint._debug(
                        "    - decoding error: %r", err
                    )

                # drop requests that aren't encoded correctly
                if isinstance(apdu, UnconfirmedRequestPDU):
                    return
                ###TODO there should be an error going back to the client
                if isinstance(apdu, ConfirmedRequestPDU):
                    return

                # keep the PCI of the original response, in particular the
                # invoke ID the application uses to match it to the request
                xpdu = Error(
                    source=apdu.pduSource,
                    destination=apdu.pduDestination,
                    networkPriority=apdu.pduNetworkPriority,
                    user_data=apdu.pduUserData,
                    invoke_id=apdu.apduInvokeID,
                    service_choice=apdu.apduService,
                    errorClass="communication",
                    errorCode="invalid-tag",
                )

        elif isinstance(apdu, (RejectPDU, AbortPDU)):
            xpdu = apdu

        else:
            raise RuntimeError(f"invalid APDU (10): {type(apdu)}")

        # continue along
        await ServiceAccessPoint.sap_response(self, xpdu)

    async def sap_confirmation(self, apdu: APDU) -> None:
        """
        This function is called when the application is responding to a request,
        the apdu may be a simple ack, complex ack, error, reject or abort.
        """
        if _debug:
            ApplicationServiceAccessPoint._debug("sap_confirmation %r", apdu)

        if isinstance(
            apdu, (SimpleAckPDU, ComplexAckPDU, ErrorPDU, RejectPDU, AbortPDU)
        ):
            # if this is a complex message, encode it as a generic
            # version before passing it to the ServerSSM
            if isinstance(apdu, APCISequence):
                apdu = apdu.encode()
                if _debug:
                    ApplicationServiceAccessPoint._debug("    - encoded apdu: %r", apdu)

            # find the appropriate server transaction
            for tr in self.serverTransactions:
                if (apdu.apduInvokeID == tr.invokeID) and (
                    apdu.pduDestination == tr.pdu_address
                ):
                    break
            else:
                return

            # pass control to the transaction
            await tr.confirmation(apdu)

        else:
            raise RuntimeError("invalid APDU (11): {type(apdu)}")
