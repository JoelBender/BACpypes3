#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Test BACnet/SC node operation
-----------------------------

The node stack (BVLL entity, codec and hub connector) against a scripted hub
connection: what the node does with the messages it receives (Clauses AB.3,
AB.5.4 and AB.6).
"""

import asyncio
import unittest

from bacpypes3.basetypes import ErrorClass, ErrorCode
from bacpypes3.comm import Client, bind
from bacpypes3.debugging import ModuleLogger, bacpypes_debugging, btox, xtob
from bacpypes3.pdu import PDU, Address, SecureConnectAddress, VirtualAddress
from bacpypes3.sc.bvll import (
    Advertisement,
    BVLLCodec,
    ConnectAccept,
    DisconnectRequest,
    EncapsulatedNPDU,
    HeartbeatACK,
    HeartbeatRequest,
    HelloHeaderOption,
    Result,
)
from bacpypes3.sc.service import (
    HUB_CONNECTOR_CONNECTED_PRIMARY,
    HubConnectorState,
    SCBVLLServiceAccessPoint,
    SCHubConnector,
)

from .test_hub_connector import (
    HUB_UUID,
    ScriptedConn,
    ScriptedConnector,
    decode,
    make_connector,
    FakeConn,
    wait_for,
)

# some debugging
_debug = 0
_log = ModuleLogger(globals())

# the VMAC of another node on the network, as inserted by the hub
REMOTE = "020000000001"
NODE_VMAC = xtob("AABBCCDDEEFF")


class Capture(Client):
    """The network layer, collects the NPDUs passed up."""

    def __init__(self, fail=False):
        super().__init__()
        self.fail = fail
        self.received = []

    async def confirmation(self, pdu):
        self.received.append(pdu)
        if self.fail:
            raise RuntimeError("upper layer failure")


class HeartbeatConn(ScriptedConn):
    """A hub connection that also answers Heartbeat-Requests."""

    async def send(self, data):
        await super().send(data)
        lpdu = decode(data)
        if isinstance(lpdu, HeartbeatRequest):
            ack = HeartbeatACK()
            ack.bvlcMessageID = lpdu.bvlcMessageID
            self.queue.put_nowait(ack.encode().pduData)


@bacpypes_debugging
class NodeTestCase(unittest.IsolatedAsyncioTestCase):
    _debug = None  # type: ignore[assignment]

    async def asyncTearDown(self):
        if hasattr(self, "connector"):
            await self.connector.close()

    async def build(self, conns=None, fail=False, **kwargs):
        """Build the node stack on a scripted hub and wait for the hub
        connection to be established."""
        self.conns = conns or [ScriptedConn()]
        self.connector = ScriptedConnector(
            {"wss://primary/": list(self.conns)}, **kwargs
        )
        self.sap = SCBVLLServiceAccessPoint(SecureConnectAddress(NODE_VMAC))
        self.capture = Capture(fail=fail)
        bind(self.capture, self.sap, BVLLCodec(), self.connector)
        self.connector.start()
        await wait_for(lambda: self.connector._state == HubConnectorState.CONNECTED)
        self.conn = self.conns[0]

    async def inject(self, blob):
        """Deliver a message from the hub and let the stack process it."""
        self.conn.queue.put_nowait(xtob(blob))
        await asyncio.sleep(0.02)

    def replies(self):
        """The messages the node sent after its Connect-Request."""
        return [decode(data) for data in self.conn.sent[1:]]

    def assert_still_connected(self):
        assert self.connector._state == HubConnectorState.CONNECTED
        assert not self.conn.closed
        assert len(self.connector.attempts) == 1

    def assert_nak(self, function, error_code, message_id, marker=0x00):
        """Exactly one NAK was sent back to the remote node."""
        replies = self.replies()
        assert len(replies) == 1, replies
        nak = replies[0]
        assert isinstance(nak, Result)
        assert nak.result_code == 0x01
        assert nak.result_function == function
        assert nak.error_class == ErrorClass.communication
        assert nak.error_code == error_code
        assert nak.error_header_marker == marker
        assert nak.bvlcMessageID == message_id
        assert nak.bvlcDestinationVirtualAddress.addrAddr == xtob(REMOTE)
        assert nak.bvlcOriginatingVirtualAddress is None


@bacpypes_debugging
class TestResults(NodeTestCase):
    """Only the state machine ends the connection (Clauses AB.3.1.1 and
    AB.6.2.2)."""

    async def test_remote_nak_keeps_connection(self):
        await self.build()
        nak = Result(
            result_function=EncapsulatedNPDU.bvlcFunction,
            result_code=0x01,
            error_class=ErrorClass.communication,
            error_code=ErrorCode.nodeDuplicateVmac,
        )
        nak.bvlcMessageID = 7
        nak.bvlcOriginatingVirtualAddress = VirtualAddress(xtob(REMOTE))
        await self.inject(btox(nak.encode().pduData))

        self.assert_still_connected()
        assert self.replies() == []
        assert self.connector.vmac.addrAddr == NODE_VMAC


@bacpypes_debugging
class TestCommonErrors(NodeTestCase):
    """BVLC-Result NAKs for messages in error (Clause AB.3.1.5)."""

    async def check(self, blob, function, error_code, message_id, marker=0x00):
        await self.build()
        await self.inject(blob)
        self.assert_nak(function, error_code, message_id, marker)
        self.assert_still_connected()
        assert self.capture.received == []

    async def test_unknown_function(self):
        await self.check(
            "0D080004" + REMOTE, 0x0D, ErrorCode.bvlcFunctionUnknown, 0x0004
        )

    async def test_truncated(self):
        await self.check(
            "04080006" + REMOTE + "01", 0x04, ErrorCode.messageIncomplete, 0x0006
        )

    async def test_header_encoding_error(self):
        # a proprietary destination option without its header data
        await self.check(
            "050A0007" + REMOTE + "1F", 0x05, ErrorCode.headerEncodingError, 0x0007
        )

    async def test_reserved_control_flags(self):
        await self.check(
            "05180008" + REMOTE, 0x05, ErrorCode.parameterOutOfRange, 0x0008
        )

    async def test_data_options_not_allowed(self):
        await self.check(
            "05090009" + REMOTE + "01", 0x05, ErrorCode.parameterOutOfRange, 0x0009
        )

    async def test_vmac_on_connection_message(self):
        # a Heartbeat-Request is only exchanged with the connection peer
        await self.check(
            "0A08000A" + REMOTE, 0x0A, ErrorCode.parameterOutOfRange, 0x000A
        )

    async def test_unexpected_data(self):
        await self.check(
            "0508000B" + REMOTE + "FF", 0x05, ErrorCode.unexpectedData, 0x000B
        )

    async def test_payload_expected(self):
        await self.check("0108000C" + REMOTE, 0x01, ErrorCode.payloadExpected, 0x000C)

    async def test_advertisement_out_of_range(self):
        await self.check(
            "0408000D" + REMOTE + "030005D905C4",
            0x04,
            ErrorCode.parameterOutOfRange,
            0x000D,
        )

    async def test_must_understand_on_control_message(self):
        # an unknown (reserved) option type that must be understood
        await self.check(
            "050A000E" + REMOTE + "4C",
            0x05,
            ErrorCode.headerNotUnderstood,
            0x000E,
            marker=0x4C,
        )

    async def test_malformed_npdu_keeps_connection(self):
        # the destination options flag is set but there are none
        await self.check("010A000F" + REMOTE, 0x01, ErrorCode.messageIncomplete, 0x000F)

    async def test_no_nak_for_broadcast(self):
        await self.build()
        await self.inject("0D0C0010" + REMOTE + "FFFFFFFFFFFF")
        assert self.replies() == []
        self.assert_still_connected()

    async def test_no_nak_for_response(self):
        await self.build()
        await self.inject("0B000011FF")  # Heartbeat-ACK, extra octet
        await self.inject("00080012" + REMOTE + "0101")  # Result, cut short
        assert self.replies() == []
        self.assert_still_connected()

    async def test_no_message_id(self):
        await self.build()
        await self.inject("0100")
        assert self.replies() == []
        self.assert_still_connected()

    async def test_oversized_message_discarded(self):
        # longer than the maximum BVLC length, discarded without a NAK and
        # the connection stays up (Clause AB.7.5.3)
        await self.build(maximum_bvlc_length=32)
        await self.inject("01080001" + REMOTE + "0120" + "00" * 21)  # 33 octets
        assert self.capture.received == []
        assert self.replies() == []
        self.assert_still_connected()

        await self.inject("01080002" + REMOTE + "0120")
        assert len(self.capture.received) == 1

    async def test_invalid_originating_vmac_discarded(self):
        # neither processed nor answered, a reply would go to every node
        # (Clauses AB.1.5.2, H.7.3)
        await self.build()
        for origin in ("FFFFFFFFFFFF", "000000000000"):
            await self.inject("01080001" + origin + "0120")  # NPDU
            await self.inject("05080002" + origin)  # Advertisement-Solicitation
            await self.inject("02080003" + origin)  # Address-Resolution
            await self.inject("0D080004" + origin)  # unknown function
        assert self.capture.received == []
        assert self.replies() == []
        self.assert_still_connected()

    async def test_unicast_for_another_node_dropped(self):
        await self.build()
        await self.inject("05080013" + REMOTE)  # a valid solicitation...
        self.conn.sent[1:] = []
        await self.inject("050C0014" + REMOTE + "020000000002")  # ...not ours
        assert self.replies() == []


@bacpypes_debugging
class TestNPDUExchange(NodeTestCase):
    async def test_npdu_delivered(self):
        await self.build()
        await self.inject("01080001" + REMOTE + "0120")
        assert len(self.capture.received) == 1
        assert self.capture.received[0].pduData == xtob("0120")
        assert self.capture.received[0].pduSource.addrAddr == xtob(REMOTE)

    async def test_outbound_to_invalid_vmac_dropped(self):
        await self.build()
        pdu = PDU(xtob("0120"), destination=Address(xtob("000000000000")))
        await self.capture.request(pdu)
        await asyncio.sleep(0.02)
        assert self.replies() == []

        # a valid one is sent
        pdu = PDU(xtob("0120"), destination=Address(xtob(REMOTE)))
        await self.capture.request(pdu)
        await asyncio.sleep(0.02)
        assert [type(lpdu) for lpdu in self.replies()] == [EncapsulatedNPDU]

    async def test_upper_layer_failure_keeps_connection(self):
        await self.build(fail=True)
        with self.assertLogs("bacpypes3.sc.service", level="ERROR"):
            await self.inject("01080001" + REMOTE + "0120")
        assert len(self.capture.received) == 1
        self.assert_still_connected()


@bacpypes_debugging
class TestAdvertisementAndAddressResolution(NodeTestCase):
    """Clauses AB.3.2 and AB.3.3."""

    async def test_advertisement_solicitation_answered(self):
        await self.build()
        await self.inject("05081234" + REMOTE)

        replies = self.replies()
        assert len(replies) == 1
        advertisement = replies[0]
        assert isinstance(advertisement, Advertisement)
        # not a response message, so it has its own Message ID
        assert advertisement.bvlcMessageID != 0x1234
        assert advertisement.bvlcDestinationVirtualAddress.addrAddr == xtob(REMOTE)
        assert advertisement.bvlcOriginatingVirtualAddress is None
        assert advertisement.hub_connection_status == HUB_CONNECTOR_CONNECTED_PRIMARY
        assert advertisement.accept_direct_connections == 0
        assert advertisement.maximum_bvlc_length == self.connector.maximum_bvlc_length
        assert advertisement.maximum_npdu_length == self.connector.maximum_npdu_length

    async def test_address_resolution_not_supported(self):
        await self.build()
        await self.inject("02080020" + REMOTE)
        self.assert_nak(0x02, ErrorCode.optionalFunctionalityNotSupported, 0x0020)

    async def test_advertisement_recorded(self):
        await self.build()
        await self.inject("04080021" + REMOTE + "010105D905C4")

        advertisement = self.connector.peer_advertisements[
            SecureConnectAddress(xtob(REMOTE))
        ]
        assert advertisement.hub_connection_status == 1
        assert advertisement.accept_direct_connections == 1
        assert advertisement.maximum_bvlc_length == 1497
        assert self.replies() == []


@bacpypes_debugging
class TestHeartbeat(NodeTestCase):
    """Clause AB.6.3."""

    async def test_missing_ack_disconnects(self):
        await self.build(
            conns=[ScriptedConn(), ScriptedConn()],
            heartbeat_timeout=0.02,
        )
        await wait_for(lambda: len(self.connector.attempts) == 2)

        sent = self.conn.sent_types()
        assert HeartbeatRequest in sent
        assert sent[-1] is DisconnectRequest
        assert self.conn.closed

    async def test_ack_keeps_connection(self):
        await self.build(conns=[HeartbeatConn()], heartbeat_timeout=0.02)
        await asyncio.sleep(0.15)

        assert self.conn.sent_types().count(HeartbeatRequest) >= 2
        self.assert_still_connected()


@bacpypes_debugging
class TestConnectionEstablishment(unittest.IsolatedAsyncioTestCase):
    """Connect-Request and Connect-Accept handling (Clauses AB.2.3.1.2 and
    AB.6.2.2), driven through the state machine handlers."""

    _debug = None  # type: ignore[assignment]

    async def asyncTearDown(self):
        self.connector._cancel_all_timers()

    async def awaiting_accept(self):
        self.connector, self.capture = make_connector()
        self.connector._conn = FakeConn()
        self.connector._state = HubConnectorState.AWAITING_WEBSOCKET
        await self.connector._fsm_ws_established()

    def accept(self, capabilities=None):
        lpdu = ConnectAccept(
            vmac_address=VirtualAddress(xtob("010203040506")),
            device_uuid=HUB_UUID,
            maximum_bvlc_length=1497,
            maximum_npdu_length=1476,
        )
        lpdu.bvlcMessageID = 0
        if capabilities is not None:
            lpdu.bvlcDestinationOptions = [HelloHeaderOption(capabilities)]
        return lpdu.encode().pduData

    def connect_nak(self, function, error_code):
        nak = Result(
            result_function=function,
            result_code=0x01,
            error_class=ErrorClass.communication,
            error_code=error_code,
        )
        nak.bvlcMessageID = 0
        return nak.encode().pduData

    async def test_connect_request_has_hello(self):
        await self.awaiting_accept()
        request = decode(self.connector._conn.sent[0])
        assert len(request.bvlcDestinationOptions) == 1
        hello = request.bvlcDestinationOptions[0]
        assert isinstance(hello, HelloHeaderOption)
        assert hello.capabilities == 0

    async def test_hub_capabilities_recorded(self):
        await self.awaiting_accept()
        await self.connector._fsm_message(self.accept(capabilities=0x01))
        assert self.connector._state == HubConnectorState.CONNECTED
        assert self.connector.peer_capabilities == 0x01

        await self.connector._close_connection()
        assert self.connector.peer_capabilities is None

    async def test_connect_request_rejected(self):
        await self.awaiting_accept()
        original = self.connector.vmac
        await self.connector._fsm_message(
            self.connect_nak(0x06, ErrorCode.parameterOutOfRange)
        )
        assert self.connector._state == HubConnectorState.IDLE
        assert self.connector.vmac is original

    async def test_other_nak_while_awaiting_accept(self):
        await self.awaiting_accept()
        await self.connector._fsm_message(
            self.connect_nak(0x01, ErrorCode.nodeDuplicateVmac)
        )
        assert self.connector._state == HubConnectorState.AWAITING_ACCEPT
        assert self.connector.vmac.addrAddr == NODE_VMAC

    async def test_npdu_before_connected_dropped(self):
        await self.awaiting_accept()
        npdu = EncapsulatedNPDU(xtob("0120"))
        npdu.bvlcMessageID = 1
        npdu.bvlcOriginatingVirtualAddress = VirtualAddress(xtob(REMOTE))
        await self.connector._fsm_message(npdu.encode().pduData)
        assert self.capture.received == []


@bacpypes_debugging
class TestVMACValidity(unittest.TestCase):
    """Clauses AB.1.5.2 and H.7.3."""

    _debug = None  # type: ignore[assignment]

    def test_is_device_vmac(self):
        assert SecureConnectAddress.is_device_vmac(NODE_VMAC)
        assert SecureConnectAddress.is_device_vmac(
            SecureConnectAddress.random().addrAddr
        )
        assert not SecureConnectAddress.is_device_vmac(xtob("FFFFFFFFFFFF"))
        assert not SecureConnectAddress.is_device_vmac(xtob("000000000000"))
        assert not SecureConnectAddress.is_device_vmac(xtob("0102030405"))
        assert not SecureConnectAddress.is_device_vmac(None)

    def test_connector_refuses_invalid_vmac(self):
        for vmac in ("FFFFFFFFFFFF", "000000000000"):
            with self.assertRaises(ValueError):
                SCHubConnector(SecureConnectAddress(xtob(vmac)), HUB_UUID, "wss://hub/")


if __name__ == "__main__":
    unittest.main()
