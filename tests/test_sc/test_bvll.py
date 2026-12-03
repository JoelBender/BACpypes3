#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Test BACnet/SC BVLL
-------------------

Encode/decode round-trip tests for all BACnet/SC BVLC message types, plus
decode tests against the wire examples published in the standard (Figures
AB-5, AB-6 and AB-7; AB-5 and AB-6 were Figures YY-5 and YY-6 in Addendum
135-2016bj).
"""

import logging
import unittest
from uuid import UUID

from bacpypes3.debugging import bacpypes_debugging, ModuleLogger, xtob
from bacpypes3.pdu import PDU, VirtualAddress
from bacpypes3.basetypes import ErrorClass, ErrorCode
from bacpypes3.errors import DecodingError
import bacpypes3.sc.bvll as sc_bvll
from bacpypes3.sc.bvll import (
    LPCI,
    LPDU,
    pdu_types,
    HeaderOption,
    SecurePathHeaderOption,
    HelloHeaderOption,
    IdentityHeaderOption,
    HintHeaderOption,
    TokenHeaderOption,
    ProprietaryHeaderOption,
    Result,
    EncapsulatedNPDU,
    AddressResolution,
    AddressResolutionACK,
    Advertisement,
    AdvertisementSolicitation,
    ConnectRequest,
    ConnectAccept,
    DisconnectRequest,
    DisconnectACK,
    HeartbeatRequest,
    HeartbeatACK,
    ProprietaryMessage,
)

# some debugging
_debug = 0
_log = ModuleLogger(globals())


def decode_lpdu(blob: str) -> LPDU:
    """Decode a hex string into an LPDU following the BVLLCodec two-step
    decode: first the link-layer header (LPCI), then the function-specific
    payload."""
    pdu = PDU(xtob(blob))
    lpci = LPCI.decode(pdu)
    lpdu = pdu_types[lpci.bvlcFunction].decode(pdu)
    LPCI.update(lpdu, lpci)
    return lpdu


def encode_hex(lpdu: LPDU) -> str:
    """Encode an LPDU and return the octets as an upper-case hex string."""
    from bacpypes3.debugging import btox

    return btox(lpdu.encode().pduData).upper()


@bacpypes_debugging
class TestHeaderOptions(unittest.TestCase):
    _debug = None  # type: ignore[assignment]

    def test_secure_path_round_trip(self):
        option = SecurePathHeaderOption()
        assert option.option_type == 1
        assert option.must_understand is True

        pdu = option.encode()
        decoded = HeaderOption.decode(pdu)
        assert isinstance(decoded, SecurePathHeaderOption)
        assert decoded.option_type == 1
        assert decoded.must_understand is True
        assert decoded.header_data_flag is False

    def test_proprietary_round_trip(self):
        option = ProprietaryHeaderOption(
            xtob("C5ECC099"),
            vendor_identifier=0x022B,
            proprietary_option_type=0xBA,
        )
        pdu = option.encode()
        decoded = HeaderOption.decode(pdu)
        assert isinstance(decoded, ProprietaryHeaderOption)
        assert decoded.option_type == 31
        assert decoded.vendor_identifier == 0x022B
        assert decoded.proprietary_option_type == 0xBA
        assert decoded.pduData == xtob("C5ECC099")

    def test_proprietary_no_data(self):
        option = ProprietaryHeaderOption(
            b"",
            vendor_identifier=0x0309,
            proprietary_option_type=0x39,
        )
        pdu = option.encode()
        decoded = HeaderOption.decode(pdu)
        assert isinstance(decoded, ProprietaryHeaderOption)
        assert decoded.vendor_identifier == 0x0309
        assert decoded.proprietary_option_type == 0x39
        assert decoded.pduData == b""


@bacpypes_debugging
class TestResult(unittest.TestCase):
    _debug = None  # type: ignore[assignment]

    def test_ack_round_trip(self):
        lpdu = Result(result_function=EncapsulatedNPDU.bvlcFunction, result_code=0x00)
        lpdu.bvlcMessageID = 0x1234

        decoded = decode_lpdu(encode_hex(lpdu))
        assert isinstance(decoded, Result)
        assert decoded.bvlcMessageID == 0x1234
        assert decoded.result_function == EncapsulatedNPDU.bvlcFunction
        assert decoded.result_code == 0x00

    def test_nak_round_trip(self):
        lpdu = Result(
            result_function=EncapsulatedNPDU.bvlcFunction,
            result_code=0x01,
            error_header_marker=0x00,
            error_class=ErrorClass.communication,
            error_code=ErrorCode.headerNotUnderstood,
            error_details="nope",
        )
        lpdu.bvlcMessageID = 0x1234

        decoded = decode_lpdu(encode_hex(lpdu))
        assert isinstance(decoded, Result)
        assert decoded.result_code == 0x01
        assert decoded.error_class == ErrorClass.communication
        assert decoded.error_code == ErrorCode.headerNotUnderstood
        assert decoded.error_details == "nope"


@bacpypes_debugging
class TestEncapsulatedNPDU(unittest.TestCase):
    _debug = None  # type: ignore[assignment]

    def test_simple_round_trip(self):
        lpdu = EncapsulatedNPDU(xtob("0104deadbeef"))
        lpdu.bvlcMessageID = 0x0001
        lpdu.bvlcDestinationVirtualAddress = VirtualAddress(xtob("010203040506"))

        decoded = decode_lpdu(encode_hex(lpdu))
        assert isinstance(decoded, EncapsulatedNPDU)
        assert decoded.bvlcMessageID == 0x0001
        assert decoded.bvlcDestinationVirtualAddress.addrAddr == xtob("010203040506")
        assert decoded.bvlcOriginatingVirtualAddress is None
        assert decoded.pduData == xtob("0104deadbeef")

    def test_broadcast_round_trip(self):
        # broadcast VMAC is FF:FF:FF:FF:FF:FF
        lpdu = EncapsulatedNPDU(xtob("0120fffe"))
        lpdu.bvlcMessageID = 0x0002
        lpdu.bvlcDestinationVirtualAddress = VirtualAddress(xtob("FFFFFFFFFFFF"))

        decoded = decode_lpdu(encode_hex(lpdu))
        assert decoded.bvlcDestinationVirtualAddress.addrAddr == xtob("FFFFFFFFFFFF")

    def test_figure_yy5_decode(self):
        """Decode the Encapsulated-NPDU wire example from the standard
        (Figure AB-5).  This message conveys a
        ReadProperty request being sent to the hub function for forwarding."""
        blob = (
            "01"  # BVLC function: Encapsulated-NPDU
            "07"  # control flags: dest vmac, dest options, data options
            "B5EC"  # message id
            "927BF71A96A2"  # destination virtual address
            # destination options
            "BF0007022BBAC5ECC099"  # proprietary option, vendor 555
            "3F0003030939"  # proprietary option, vendor 777
            # data options
            "01"  # secure path option
            # payload (npdu)
            "0104"
            "0000010C0C000000051955"
        )
        lpdu = decode_lpdu(blob)

        assert isinstance(lpdu, EncapsulatedNPDU)
        assert lpdu.bvlcMessageID == 0xB5EC
        assert lpdu.bvlcOriginatingVirtualAddress is None
        assert lpdu.bvlcDestinationVirtualAddress.addrAddr == xtob("927BF71A96A2")

        # two destination options, both proprietary
        assert len(lpdu.bvlcDestinationOptions) == 2
        opt0 = lpdu.bvlcDestinationOptions[0]
        assert isinstance(opt0, ProprietaryHeaderOption)
        assert opt0.vendor_identifier == 555
        assert opt0.proprietary_option_type == 0xBA
        assert opt0.pduData == xtob("C5ECC099")
        assert opt0.more_options is True

        opt1 = lpdu.bvlcDestinationOptions[1]
        assert isinstance(opt1, ProprietaryHeaderOption)
        assert opt1.vendor_identifier == 777
        assert opt1.proprietary_option_type == 0x39
        assert opt1.more_options is False

        # one data option: secure path
        assert len(lpdu.bvlcDataOptions) == 1
        assert isinstance(lpdu.bvlcDataOptions[0], SecurePathHeaderOption)

        # payload is the encapsulated npdu
        assert lpdu.pduData == xtob("01040000010C0C000000051955")


@bacpypes_debugging
class TestAddressResolution(unittest.TestCase):
    _debug = None  # type: ignore[assignment]

    def test_address_resolution_round_trip(self):
        lpdu = AddressResolution()
        lpdu.bvlcMessageID = 0x0003
        decoded = decode_lpdu(encode_hex(lpdu))
        assert isinstance(decoded, AddressResolution)
        assert decoded.bvlcMessageID == 0x0003

    def test_address_resolution_ack_round_trip(self):
        uris = "wss://host.example.org:47808/path wss://10.0.0.1/x"
        lpdu = AddressResolutionACK(uris)
        lpdu.bvlcMessageID = 0x0004
        decoded = decode_lpdu(encode_hex(lpdu))
        assert isinstance(decoded, AddressResolutionACK)
        assert decoded.websocket_uris == uris

    def test_address_resolution_ack_empty(self):
        lpdu = AddressResolutionACK("")
        lpdu.bvlcMessageID = 0x0005
        decoded = decode_lpdu(encode_hex(lpdu))
        assert decoded.websocket_uris == ""


@bacpypes_debugging
class TestAdvertisement(unittest.TestCase):
    _debug = None  # type: ignore[assignment]

    def test_advertisement_round_trip(self):
        lpdu = Advertisement(
            hub_connection_status=1,
            accept_direct_connections=0,
            maximum_bvlc_length=1497,
            maximum_npdu_length=1476,
        )
        lpdu.bvlcMessageID = 0x0006
        decoded = decode_lpdu(encode_hex(lpdu))
        assert isinstance(decoded, Advertisement)
        assert decoded.hub_connection_status == 1
        assert decoded.accept_direct_connections == 0
        assert decoded.maximum_bvlc_length == 1497
        assert decoded.maximum_npdu_length == 1476

    def test_advertisement_solicitation_round_trip(self):
        lpdu = AdvertisementSolicitation()
        lpdu.bvlcMessageID = 0x0007
        decoded = decode_lpdu(encode_hex(lpdu))
        assert isinstance(decoded, AdvertisementSolicitation)
        assert decoded.bvlcMessageID == 0x0007


@bacpypes_debugging
class TestConnect(unittest.TestCase):
    _debug = None  # type: ignore[assignment]

    def test_connect_request_round_trip(self):
        vmac = VirtualAddress(xtob("020304050607"))
        uuid = UUID("f81d4fae-7dec-11d0-a765-00a0c91e6bf6")
        lpdu = ConnectRequest(
            vmac_address=vmac,
            device_uuid=uuid,
            maximum_bvlc_length=1497,
            maximum_npdu_length=1476,
        )
        lpdu.bvlcMessageID = 0x0008
        decoded = decode_lpdu(encode_hex(lpdu))
        assert isinstance(decoded, ConnectRequest)
        assert decoded.vmac_address.addrAddr == xtob("020304050607")
        assert decoded.device_uuid == uuid
        assert decoded.maximum_bvlc_length == 1497
        assert decoded.maximum_npdu_length == 1476

    def test_connect_accept_round_trip(self):
        vmac = VirtualAddress(xtob("0A0B0C0D0E0F"))
        uuid = UUID("f81d4fae-7dec-11d0-a765-00a0c91e6bf6")
        lpdu = ConnectAccept(
            vmac_address=vmac,
            device_uuid=uuid,
            maximum_bvlc_length=61327,
            maximum_npdu_length=1497,
        )
        lpdu.bvlcMessageID = 0x0009
        decoded = decode_lpdu(encode_hex(lpdu))
        assert isinstance(decoded, ConnectAccept)
        assert decoded.vmac_address.addrAddr == xtob("0A0B0C0D0E0F")
        assert decoded.device_uuid == uuid
        assert decoded.maximum_bvlc_length == 61327
        assert decoded.maximum_npdu_length == 1497


@bacpypes_debugging
class TestConnectionControl(unittest.TestCase):
    _debug = None  # type: ignore[assignment]

    def test_disconnect_request_round_trip(self):
        lpdu = DisconnectRequest()
        lpdu.bvlcMessageID = 0x000A
        decoded = decode_lpdu(encode_hex(lpdu))
        assert isinstance(decoded, DisconnectRequest)
        assert decoded.bvlcMessageID == 0x000A

    def test_disconnect_ack_round_trip(self):
        lpdu = DisconnectACK()
        lpdu.bvlcMessageID = 0x000B
        decoded = decode_lpdu(encode_hex(lpdu))
        assert isinstance(decoded, DisconnectACK)

    def test_heartbeat_request_round_trip(self):
        lpdu = HeartbeatRequest()
        lpdu.bvlcMessageID = 0x000C
        decoded = decode_lpdu(encode_hex(lpdu))
        assert isinstance(decoded, HeartbeatRequest)

    def test_heartbeat_ack_round_trip(self):
        lpdu = HeartbeatACK()
        lpdu.bvlcMessageID = 0x000D
        decoded = decode_lpdu(encode_hex(lpdu))
        assert isinstance(decoded, HeartbeatACK)


@bacpypes_debugging
class TestProprietaryMessage(unittest.TestCase):
    _debug = None  # type: ignore[assignment]

    def test_proprietary_message_round_trip(self):
        lpdu = ProprietaryMessage(555, 0x2A, xtob("cafe"))
        lpdu.bvlcMessageID = 0x000E
        decoded = decode_lpdu(encode_hex(lpdu))
        assert isinstance(decoded, ProprietaryMessage)
        assert decoded.vendor_identifier == 555
        assert decoded.proprietary_function == 0x2A
        assert decoded.pduData == xtob("cafe")


def decode_option(blob: str) -> HeaderOption:
    """Decode a single header option from a hex string, all of the octets
    must belong to the option."""
    pdu = PDU(xtob(blob))
    option = HeaderOption.decode(pdu)
    assert pdu.pduData == b""
    return option


def option_hex(option: HeaderOption) -> str:
    from bacpypes3.debugging import btox

    return btox(option.encode().pduData).upper()


# Figure AB-5, with the Secure Path data option split out
FIGURE_AB5_HEAD = (
    "01"  # BVLC function: Encapsulated-NPDU
    "07"  # control flags: dest vmac, dest options, data options
    "B5EC"  # message id
    "927BF71A96A2"  # destination virtual address
    "BF0007022BBAC5ECC099"  # proprietary option, vendor 555
    "3F0003030939"  # proprietary option, vendor 777
)
FIGURE_AB5_NPDU = "01040000010C0C000000051955"


@bacpypes_debugging
class TestStandardHeaderOptions(unittest.TestCase):
    """The standard header options of Clause AB.2.3.1."""

    _debug = None  # type: ignore[assignment]

    def test_secure_path_every_segment(self):
        """Secure Path is sent with bit 6 set (Clause AB.2.3.1.1), which in a
        data options list is 'Every Segment'."""
        option = SecurePathHeaderOption()
        assert option.every_segment is True
        assert option.header_marker == 0x41
        assert option_hex(option) == "41"

    def test_secure_path_figure_encoding_preserved(self):
        """Figure AB-5 encodes Secure Path as X'01', decoding keeps it."""
        option = decode_option("01")
        assert isinstance(option, SecurePathHeaderOption)
        assert option.every_segment is False
        assert option_hex(option) == "01"

        assert option_hex(SecurePathHeaderOption(every_segment=False)) == "01"

    def test_hello_round_trip(self):
        option = HelloHeaderOption(capabilities=HelloHeaderOption.IDENTITY_RELAY)
        assert option.identity_relay is True
        assert option_hex(option) == "22000101"

        decoded = decode_option("22000101")
        assert isinstance(decoded, HelloHeaderOption)
        assert decoded.capabilities == 0x01
        assert decoded.identity_relay is True
        assert decoded.must_understand is False

        assert HelloHeaderOption().identity_relay is False

    def test_hello_length(self):
        """The Hello header length shall be 1 (Clause AB.2.3.1.2)."""
        with self.assertRaises(DecodingError):
            decode_option("2200020100")
        with self.assertRaises(DecodingError):
            decode_option("02")

    def test_identity_round_trip(self):
        """Identity is an 'every segment' data option (Clause AB.2.3.1.3)."""
        option = IdentityHeaderOption(1234)
        assert option.every_segment is True
        assert option_hex(option) == "6300030004D2"

        decoded = decode_option("6300030004D2")
        assert isinstance(decoded, IdentityHeaderOption)
        assert decoded.device_instance == 1234
        assert decoded.every_segment is True

    def test_identity_malformed(self):
        with self.assertRaises(DecodingError):
            decode_option("63000204D2")
        with self.assertRaises(DecodingError):
            decode_option("630003FFFFFF")
        with self.assertRaises(ValueError):
            IdentityHeaderOption(0x400000)

    def test_hint_and_token_round_trip(self):
        """Hint and Token are 'first segment' data options with opaque data."""
        hint = HintHeaderOption(xtob("0102030405"))
        assert hint.every_segment is False
        assert option_hex(hint) == "2400050102030405"
        decoded = decode_option("2400050102030405")
        assert isinstance(decoded, HintHeaderOption)
        assert decoded.pduData == xtob("0102030405")

        token = TokenHeaderOption(xtob("cafe"))
        assert option_hex(token) == "250002CAFE"
        decoded = decode_option("250002CAFE")
        assert isinstance(decoded, TokenHeaderOption)
        assert decoded.pduData == xtob("cafe")

    def test_token_requires_data(self):
        with self.assertRaises(DecodingError):
            decode_option("05")

    def test_proprietary_marker_without_data(self):
        """A proprietary option always carries header data, even with no
        proprietary data, so the marker has the data flag set."""
        option = ProprietaryHeaderOption(
            b"", vendor_identifier=777, proprietary_option_type=0x39
        )
        assert option.header_marker == 0x3F
        assert option_hex(option) == "3F0003030939"


@bacpypes_debugging
class TestMalformedHeaderOptions(unittest.TestCase):
    """Header options whose flags and lengths disagree with Clause AB.2.3."""

    _debug = None  # type: ignore[assignment]

    def decode(self, blob: str) -> LPDU:
        return decode_lpdu(blob)

    def test_secure_path_with_data(self):
        """Secure Path has no header data, the octets must not be left in
        the stream to be decoded as the next option."""
        with self.assertRaises(DecodingError):
            self.decode("01020000A1000100020104")

    def test_proprietary_without_data_flag(self):
        with self.assertRaises(DecodingError):
            self.decode("010200001F0104AABB")

    def test_proprietary_too_short(self):
        with self.assertRaises(DecodingError):
            self.decode("010200003F0002022B0104")

    def test_header_length_past_end(self):
        with self.assertRaises(DecodingError):
            self.decode("010200002C0010AABB")

    def test_truncated_option_list(self):
        """The options flag is set but the list is missing, or the last
        option says more options follow."""
        with self.assertRaises(DecodingError):
            self.decode("01020000")
        with self.assertRaises(DecodingError):
            self.decode("010200008C")

    def test_unknown_option_round_trip(self):
        """An unknown option type is kept as received, including a set data
        flag with zero octets of data (an empty 'Header Data' field)."""
        for blob in ("010200002C00000100", "01020000CC0C0100"):
            lpdu = self.decode(blob)
            assert encode_hex(lpdu) == blob

    def test_data_option_every_segment(self):
        lpdu = self.decode("010100004C0100")
        option = lpdu.bvlcDataOptions[0]
        assert option.option_type == 12
        assert option.every_segment is True
        assert option.must_understand is True


@bacpypes_debugging
class TestFigures(unittest.TestCase):
    """The encoding examples of Clause AB.2.17."""

    _debug = None  # type: ignore[assignment]

    def test_figure_ab5_round_trip(self):
        blob = FIGURE_AB5_HEAD + "01" + FIGURE_AB5_NPDU
        assert encode_hex(decode_lpdu(blob)) == blob

    def test_figure_ab5_encode(self):
        """Build Figure AB-5 from scratch.  The Secure Path option is sent as
        X'41' rather than the X'01' of the figure, see Clause AB.2.3.1.1."""
        lpdu = EncapsulatedNPDU(xtob(FIGURE_AB5_NPDU))
        lpdu.bvlcMessageID = 0xB5EC
        lpdu.bvlcDestinationVirtualAddress = VirtualAddress(xtob("927BF71A96A2"))
        lpdu.bvlcDestinationOptions = [
            ProprietaryHeaderOption(
                xtob("C5ECC099"), vendor_identifier=555, proprietary_option_type=0xBA
            ),
            ProprietaryHeaderOption(
                b"", vendor_identifier=777, proprietary_option_type=0x39
            ),
        ]
        lpdu.bvlcDataOptions = [SecurePathHeaderOption()]
        assert encode_hex(lpdu) == FIGURE_AB5_HEAD + "41" + FIGURE_AB5_NPDU

        lpdu.bvlcDataOptions = [SecurePathHeaderOption(every_segment=False)]
        assert encode_hex(lpdu) == FIGURE_AB5_HEAD + "01" + FIGURE_AB5_NPDU

    def test_figure_ab7(self):
        """BVLC-Result NAK without 'Error Details'."""
        blob = (
            "00"  # BVLC function: BVLC-Result
            "08"  # control flags: originating vmac
            "B5EC"  # message id
            "927BF71A96A2"  # originating virtual address
            "01"  # result for Encapsulated-NPDU
            "01"  # NAK
            "3F"  # error header marker
            "0007"  # error class: COMMUNICATION
            "0117"  # error code: proprietary (279)
        )
        lpdu = decode_lpdu(blob)
        assert isinstance(lpdu, Result)
        assert lpdu.bvlcOriginatingVirtualAddress.addrAddr == xtob("927BF71A96A2")
        assert lpdu.result_function == EncapsulatedNPDU.bvlcFunction
        assert lpdu.result_code == 0x01
        assert lpdu.error_header_marker == 0x3F
        assert lpdu.error_class == ErrorClass.communication
        assert lpdu.error_code == 279
        assert lpdu.error_details == ""
        assert encode_hex(lpdu) == blob


@bacpypes_debugging
class TestMalformedPayloads(unittest.TestCase):
    _debug = None  # type: ignore[assignment]

    def test_result_invalid_utf8(self):
        with self.assertRaises(DecodingError):
            decode_lpdu("0000000001010000070111FF")

    def test_result_invalid_code(self):
        with self.assertRaises(DecodingError):
            decode_lpdu("000000000105")

    def test_address_resolution_ack_invalid_utf8(self):
        with self.assertRaises(DecodingError):
            decode_lpdu("03000000FF")

    def test_connect_request_truncated(self):
        with self.assertRaises(DecodingError):
            decode_lpdu("06000000020304050607")


class _RaisingHandler(logging.Handler):
    """Format every record so that a bad format string raises in the test
    rather than being printed by logging's error handler."""

    def emit(self, record):
        record.getMessage()


@bacpypes_debugging
class TestContents(unittest.TestCase):
    _debug = None  # type: ignore[assignment]

    def all_messages(self):
        vmac = VirtualAddress(xtob("020304050607"))
        uuid = UUID("f81d4fae-7dec-11d0-a765-00a0c91e6bf6")
        nak = Result(
            result_function=EncapsulatedNPDU.bvlcFunction,
            result_code=0x01,
            error_class=ErrorClass.communication,
            error_code=ErrorCode.headerNotUnderstood,
            error_details="nope",
        )
        npdu = EncapsulatedNPDU(xtob("0100"))
        npdu.bvlcDestinationOptions = [HelloHeaderOption(1)]
        npdu.bvlcDataOptions = [SecurePathHeaderOption(), IdentityHeaderOption(99)]
        return [
            Result(result_function=EncapsulatedNPDU.bvlcFunction, result_code=0x00),
            nak,
            npdu,
            AddressResolution(),
            AddressResolutionACK("wss://a wss://b"),
            Advertisement(1, 0, 1497, 1476),
            AdvertisementSolicitation(),
            ConnectRequest(vmac, uuid, 1497, 1476),
            ConnectAccept(vmac, uuid, 1497, 1476),
            DisconnectRequest(),
            DisconnectACK(),
            HeartbeatRequest(),
            HeartbeatACK(),
            ProprietaryMessage(555, 0x2A, xtob("cafe")),
        ]

    def test_dict_contents(self):
        """Every message type renders its decoded fields."""
        for lpdu in self.all_messages():
            lpdu.bvlcMessageID = 0x0101
            decoded = decode_lpdu(encode_hex(lpdu))
            contents = decoded.dict_contents()
            assert contents["bvlcFunction"] == lpdu.bvlcFunction
            assert contents["bvlcMessageID"] == 0x0101
            assert "tbd" not in contents

    def test_dict_contents_fields(self):
        messages = {
            type(m).__name__ + str(i): m for i, m in enumerate(self.all_messages())
        }
        for lpdu in messages.values():
            lpdu.bvlcMessageID = 1

        contents = messages["Result1"].dict_contents()
        assert contents["error_class"] == "communication"
        assert contents["error_code"] == "header-not-understood"
        assert contents["error_details"] == "nope"

        contents = messages["EncapsulatedNPDU2"].dict_contents()
        assert contents["data"] == "01:00"
        assert contents["bvlcDestinationOptions"][0]["capabilities"] == 1
        assert contents["bvlcDestinationOptions"][0]["must_understand"] is False
        assert contents["bvlcDataOptions"][0]["every_segment"] is True
        assert contents["bvlcDataOptions"][1]["device_instance"] == 99

        contents = messages["ConnectRequest7"].dict_contents()
        assert contents["vmac_address"] == "0x020304050607"
        assert contents["device_uuid"] == "f81d4fae-7dec-11d0-a765-00a0c91e6bf6"

        contents = messages["ProprietaryMessage13"].dict_contents()
        assert contents["vendor_identifier"] == 555
        assert contents["data"] == "ca:fe"

    def test_debug_format_strings(self):
        """With debugging turned on every message can be built, encoded and
        decoded without a logging format error."""
        logger = logging.getLogger("bacpypes3.sc.bvll")
        handler = _RaisingHandler()
        old_level, old_debug = logger.level, sc_bvll._debug
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
        sc_bvll._debug = 1
        try:
            for lpdu in self.all_messages():
                lpdu.bvlcMessageID = 1
                decode_lpdu(encode_hex(lpdu))
        finally:
            sc_bvll._debug = old_debug
            logger.setLevel(old_level)
            logger.removeHandler(handler)


if __name__ == "__main__":
    unittest.main()
