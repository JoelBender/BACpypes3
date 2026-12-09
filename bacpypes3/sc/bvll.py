"""
BACnet Secure Connect Virtual Link Layer Protocol Data Units
"""

from __future__ import annotations

from uuid import UUID
from typing import Any, Dict, Callable, List, Optional, Tuple, Union

from ..errors import DecodingError, EncodingError
from ..debugging import ModuleLogger, DebugContents, bacpypes_debugging, btox

from ..pdu import VirtualAddress, PCI, PDUData, PDU
from ..comm import Client, Server
from ..basetypes import ErrorClass, ErrorCode

# some debugging
_debug = 0
_log = ModuleLogger(globals())

# a dictionary of functions and LPDU classes
pdu_types = {}


def register_bvlpdu_type(class_):
    pdu_types[class_.bvlcFunction] = class_
    return class_


#
#   HeaderOption
#

#
#   BVLCDecodingError
#


class BVLCDecodingError(DecodingError):
    """
    A BVLC message could not be decoded, `error_code` is the 'Error Code' a
    BVLC-Result NAK reports it with (Clause AB.3.1.5).  Running out of octets
    is a plain DecodingError, which is MESSAGE_INCOMPLETE.
    """

    def __init__(self, message: str, error_code: int) -> None:
        super().__init__(message)
        self.error_code = error_code


# header marker bits (Clause AB.2.3)
MORE_OPTIONS = 0x80
MUST_UNDERSTAND = 0x40  # in a Destination Options list
EVERY_SEGMENT = 0x40  # the same bit in a Data Options list
HEADER_DATA_FLAG = 0x20
HEADER_OPTION_TYPE = 0x1F

# header option classes by numeric header option type (Table AB-3)
header_option_types: Dict[int, type] = {}


def register_header_option_type(class_):
    header_option_types[class_.header_option_type] = class_
    return class_


@bacpypes_debugging
class HeaderOption(PDUData, DebugContents):
    """
    Header Option (Clause AB.2.3).

    Bit 6 of the header marker is 'Must Understand' when the option is in a
    'Destination Options' list and 'Every Segment' when it is in a 'Data
    Options' list.  Both names refer to the same flag, `every_segment` is an
    alias of `must_understand`.

    The 'Header Data' octets are the PDU data of a generic header option;
    subclasses for the standard option types build them from their fields.
    """

    _debug: Callable[..., None]
    _debug_contents: Tuple[str, ...] = (
        "option_type",
        "header_data_flag",
        "must_understand",
        "more_options",
        "header_marker",
        "header_length",
    )
    debug_contents = DebugContents.debug_contents  # type: ignore[assignment]

    # None: the 'Header Data' field is optional (unknown option types)
    # True: the option type requires it, False: the option type has none
    header_data_required: Optional[bool] = None

    option_type: int = 0
    header_data_flag: bool = False
    must_understand: bool = False
    more_options: bool = False

    header_length: int = 0

    def __init__(
        self,
        *args,
        option_type: int = 0,
        header_data_flag: bool = False,
        must_understand: bool = False,
        every_segment: bool = False,
        more_options: bool = False,
        **kwargs,
    ) -> None:
        if _debug:
            HeaderOption._debug(
                "__init__ %r option_type=%r header_data_flag=%r must_understand=%r every_segment=%r more_options=%r",
                args,
                option_type,
                header_data_flag,
                must_understand,
                every_segment,
                more_options,
            )
        PDUData.__init__(self, *args)

        self.option_type = option_type
        self.header_data_flag = header_data_flag
        self.must_understand = must_understand or every_segment
        self.more_options = more_options

        self._update_header_data()

    @property
    def every_segment(self) -> bool:
        """Bit 6 of the header marker of an option in a 'Data Options' list."""
        return self.must_understand

    @every_segment.setter
    def every_segment(self, value: bool) -> None:
        self.must_understand = value

    def encode_header_data(self) -> bytes:
        """Return the 'Header Data' octets of this option."""
        return bytes(self.pduData)

    @classmethod
    def decode_header_data(class_, data: bytearray) -> HeaderOption:
        """Return an option built from the 'Header Data' octets."""
        return class_(data)

    def _update_header_data(self) -> bytes:
        """Make the 'Header Data Flag' and the header length agree with the
        contents and return the 'Header Data' octets.  A flag that is set with
        no data is kept, it is an empty 'Header Data' field and encodes
        differently from an absent one (Clause AB.2.3)."""
        data = self.encode_header_data()

        if self.header_data_required is None:
            if data:
                self.header_data_flag = True
        else:
            self.header_data_flag = self.header_data_required
        self.header_length = len(data) if self.header_data_flag else 0

        return data

    @property
    def header_marker(self) -> int:
        """The 'Header Marker' octet as encode() sends it, built from the
        current fields so it never goes stale."""
        self._update_header_data()

        header_marker = self.option_type & HEADER_OPTION_TYPE
        if self.header_data_flag:
            header_marker |= HEADER_DATA_FLAG
        if self.must_understand:
            header_marker |= MUST_UNDERSTAND
        if self.more_options:
            header_marker |= MORE_OPTIONS
        return header_marker

    def encode(self) -> PDU:
        """Encode the contents of the HeaderOption into a PDU."""
        if _debug:
            HeaderOption._debug("encode")

        data = self._update_header_data()
        if self.header_data_flag and (len(data) > 0xFFFF):
            raise EncodingError("header data too long")

        pdu = PDU()
        pdu.put(self.header_marker)
        if self.header_data_flag:
            pdu.put_short(self.header_length)
            pdu.put_data(data)

        return pdu

    @classmethod
    def decode(class_, pdu: PDU) -> HeaderOption:
        """
        Decode the contents of the PDU and return a HeaderOption or one
        of its subclasses.  The 'Header Data Flag' and 'Header Length' decide
        how many octets belong to the option, the option type decides how
        they are interpreted.
        """
        if _debug:
            HeaderOption._debug("decode %r", pdu)

        header_marker = pdu.get()
        option_type = header_marker & HEADER_OPTION_TYPE
        header_data_flag = bool(header_marker & HEADER_DATA_FLAG)

        header_length = 0
        header_data = bytearray()
        if header_data_flag:
            header_length = pdu.get_short()
            header_data = pdu.get_data(header_length)

        option_class = header_option_types.get(option_type, HeaderOption)
        if (option_class.header_data_required is True) and (not header_data_flag):
            raise BVLCDecodingError(
                f"header option type {option_type} requires header data",
                ErrorCode.headerEncodingError,
            )
        if (option_class.header_data_required is False) and header_data_flag:
            raise BVLCDecodingError(
                f"header option type {option_type} has no header data",
                ErrorCode.headerEncodingError,
            )

        hpdu = option_class.decode_header_data(header_data)

        # the marker as received
        hpdu.option_type = option_type
        hpdu.header_data_flag = header_data_flag
        hpdu.must_understand = bool(header_marker & MUST_UNDERSTAND)
        hpdu.more_options = bool(header_marker & MORE_OPTIONS)
        hpdu.header_length = header_length

        return hpdu

    def option_contents(self, use_dict: Dict[str, Any], include_data: bool) -> None:
        """Add the option-specific fields to a dict_contents() dictionary."""
        if include_data and self.header_data_flag:
            use_dict["data"] = btox(self.encode_header_data(), ":")

    def dict_contents(  # type: ignore[override]
        self,
        use_dict: Optional[Dict[str, Any]] = None,
        *,
        as_class: Union[Callable[[], Dict[str, Any]]] = dict,
        include_data: Optional[bool] = True,
        data_option: bool = False,
    ) -> Dict[str, Any]:
        """Return the contents of the option as a dict.  Bit 6 is named
        'every_segment' for an option in a 'Data Options' list and
        'must_understand' otherwise."""
        if use_dict is None:
            use_dict = as_class()

        use_dict["option_type"] = self.option_type
        use_dict["header_marker"] = self.header_marker
        use_dict["more_options"] = self.more_options
        use_dict["every_segment" if data_option else "must_understand"] = (
            self.must_understand
        )
        use_dict["header_data_flag"] = self.header_data_flag
        self.option_contents(use_dict, bool(include_data))

        return use_dict


@register_header_option_type
class SecurePathHeaderOption(HeaderOption):
    """
    Secure Path (Clause AB.2.3.1.1), a data option without header data.

    The marker row in Clause AB.2.3.1.1 sets bit 6, which in a 'Data Options'
    list is 'Every Segment' (Clause 5.2.1.1), so it is sent with every segment.
    Figure AB-5 encodes the option as X'01' with bit 6 clear; both encodings
    are accepted and preserved when decoded.
    """

    header_option_type = 1
    header_data_required = False

    def __init__(self, *, every_segment: bool = True, more_options: bool = False):
        HeaderOption.__init__(
            self,
            option_type=1,
            every_segment=every_segment,
            more_options=more_options,
        )

    @classmethod
    def decode_header_data(class_, data: bytearray) -> HeaderOption:
        return class_()


@register_header_option_type
class HelloHeaderOption(HeaderOption):
    """
    Hello (Clause AB.2.3.1.2), a destination option of Connect-Request and
    Connect-Accept carrying the capabilities of the connecting peer.
    """

    _debug_contents: Tuple[str, ...] = ("capabilities",)

    header_option_type = 2
    header_data_required = True

    # capabilities bits
    IDENTITY_RELAY = 0x01

    capabilities: int = 0

    def __init__(
        self,
        capabilities: int = 0,
        *,
        must_understand: bool = False,
        more_options: bool = False,
    ):
        if not (0 <= capabilities <= 0xFF):
            raise ValueError("capabilities")
        HeaderOption.__init__(
            self,
            option_type=2,
            must_understand=must_understand,
            more_options=more_options,
        )
        self.capabilities = capabilities
        self._update_header_data()

    @property
    def identity_relay(self) -> bool:
        return bool(self.capabilities & HelloHeaderOption.IDENTITY_RELAY)

    def encode_header_data(self) -> bytes:
        return bytes([self.capabilities])

    @classmethod
    def decode_header_data(class_, data: bytearray) -> HeaderOption:
        if len(data) != 1:
            raise BVLCDecodingError(
                "Hello header data length must be 1", ErrorCode.headerEncodingError
            )
        return class_(capabilities=data[0])

    def option_contents(self, use_dict: Dict[str, Any], include_data: bool) -> None:
        use_dict["capabilities"] = self.capabilities
        use_dict["identity_relay"] = self.identity_relay


@register_header_option_type
class IdentityHeaderOption(HeaderOption):
    """
    Identity (Clause AB.2.3.1.3), a data option with the device instance of
    the sender.  It is designated an "every segment" attribute, so bit 6 is
    set by default (the marker row in the clause gives 'Must Understand' = 0).
    """

    _debug_contents: Tuple[str, ...] = ("device_instance",)

    header_option_type = 3
    header_data_required = True

    device_instance: int = 0

    def __init__(
        self,
        device_instance: int = 0,
        *,
        every_segment: bool = True,
        more_options: bool = False,
    ):
        if not (0 <= device_instance <= 0x3FFFFF):
            raise ValueError("device_instance")
        HeaderOption.__init__(
            self,
            option_type=3,
            every_segment=every_segment,
            more_options=more_options,
        )
        self.device_instance = device_instance
        self._update_header_data()

    def encode_header_data(self) -> bytes:
        return self.device_instance.to_bytes(3, "big")

    @classmethod
    def decode_header_data(class_, data: bytearray) -> HeaderOption:
        if len(data) != 3:
            raise BVLCDecodingError(
                "Identity header data length must be 3", ErrorCode.headerEncodingError
            )
        device_instance = int.from_bytes(data, "big")
        if device_instance > 0x3FFFFF:
            raise BVLCDecodingError(
                "Identity device instance out of range", ErrorCode.parameterOutOfRange
            )
        return class_(device_instance=device_instance)

    def option_contents(self, use_dict: Dict[str, Any], include_data: bool) -> None:
        use_dict["device_instance"] = self.device_instance


@register_header_option_type
class HintHeaderOption(HeaderOption):
    """
    Hint (Clause AB.2.3.1.4), a "first segment" data option.  The header data
    is the encoded BACnetAuthorizationScope, kept as octets.
    """

    header_option_type = 4
    header_data_required = True

    def __init__(self, *args, every_segment: bool = False, more_options: bool = False):
        HeaderOption.__init__(
            self,
            *args,
            option_type=4,
            every_segment=every_segment,
            more_options=more_options,
        )


@register_header_option_type
class TokenHeaderOption(HeaderOption):
    """
    Token (Clause AB.2.3.1.5), a "first segment" data option.  The header data
    is the encoded BACnetAccessToken, kept as octets.
    """

    header_option_type = 5
    header_data_required = True

    def __init__(self, *args, every_segment: bool = False, more_options: bool = False):
        HeaderOption.__init__(
            self,
            *args,
            option_type=5,
            every_segment=every_segment,
            more_options=more_options,
        )


@register_header_option_type
class ProprietaryHeaderOption(HeaderOption):
    """
    Proprietary header option (Clause AB.2.3.2).  The header data is the
    vendor identifier, the proprietary option type and the PDU data.
    """

    _debug: Callable[..., None]
    _debug_contents: Tuple[str, ...] = ("vendor_identifier", "proprietary_option_type")

    header_option_type = 31
    header_data_required = True

    vendor_identifier: int = 0
    proprietary_option_type: int = 0

    def __init__(
        self,
        *args,
        vendor_identifier: int = 0,
        proprietary_option_type: int = 0,
        **kwargs,
    ):
        if _debug:
            ProprietaryHeaderOption._debug(
                "__init__ %r %r", vendor_identifier, proprietary_option_type
            )
        HeaderOption.__init__(self, *args, option_type=31, **kwargs)

        self.vendor_identifier = vendor_identifier
        self.proprietary_option_type = proprietary_option_type
        self._update_header_data()

    def encode_header_data(self) -> bytes:
        return (
            self.vendor_identifier.to_bytes(2, "big")
            + bytes([self.proprietary_option_type])
            + bytes(self.pduData)
        )

    @classmethod
    def decode_header_data(class_, data: bytearray) -> HeaderOption:
        if len(data) < 3:
            raise BVLCDecodingError(
                "proprietary header data shorter than 3 octets",
                ErrorCode.headerEncodingError,
            )
        return class_(
            data[3:],
            vendor_identifier=int.from_bytes(data[0:2], "big"),
            proprietary_option_type=data[2],
        )

    def option_contents(self, use_dict: Dict[str, Any], include_data: bool) -> None:
        use_dict["vendor_identifier"] = self.vendor_identifier
        use_dict["proprietary_option_type"] = self.proprietary_option_type
        if include_data:
            use_dict["data"] = btox(self.pduData, ":")


#
#   LPCI
#


@bacpypes_debugging
class LPCI(PCI, DebugContents):
    """
    Link Layer Protocol Control Information
    """

    _debug: Callable[..., None]
    _debug_contents: Tuple[str, ...] = (
        "bvlcFunction",
        "bvlcControlFlags",
        "bvlcMessageID",
        "bvlcOriginatingVirtualAddress",
        "bvlcDestinationVirtualAddress",
        "bvlcDestinationOptions+",
        "bvlcDataOptions+",
    )

    result = 0x00
    encapsulatedNPDU = 0x01
    addressResolution = 0x02
    addressResolutionACK = 0x03
    advertisement = 0x04
    advertisementSolicitation = 0x05
    connectRequest = 0x06
    connectAccept = 0x07
    disconnectRequest = 0x08
    disconnectACK = 0x09
    heartbeatRequest = 0x0A
    heartbeatACK = 0x0B
    proprietaryMessage = 0x0C

    bvlcFunction: int
    bvlcControlFlags: int
    bvlcMessageID: int
    bvlcOriginatingVirtualAddress: Optional[VirtualAddress] = None
    bvlcDestinationVirtualAddress: Optional[VirtualAddress] = None
    bvlcDestinationOptions: List[HeaderOption]
    bvlcDataOptions: List[HeaderOption]

    def __init__(self, *args, **kwargs) -> None:
        if _debug:
            LPCI._debug("__init__ %r %r", args, kwargs)
        PCI.__init__(self, *args, **kwargs)

        self.bvlcDestinationOptions = []
        self.bvlcDataOptions = []

    def update(self, bvlci: LPCI) -> None:  # type: ignore[override]
        if _debug:
            LPCI._debug("update %r", bvlci)

        PCI.update(self, bvlci)

        # skip over fields that aren't set, strip the DebugContents suffix
        # from the header option lists and give self its own copy
        for k in LPCI._debug_contents:
            k = k.rstrip("+")
            if hasattr(bvlci, k):
                v = getattr(bvlci, k)
                setattr(self, k, list(v) if isinstance(v, list) else v)

    def encode(self) -> PDU:
        """Encode the contents of the LPCI into a PDU."""
        if _debug:
            LPCI._debug("encode")

        # create a PDU and save the PCI contents
        pdu = PDU()
        PCI.update(pdu, self)

        # save the function
        pdu.put(self.bvlcFunction)

        control_flags = 0
        if self.bvlcOriginatingVirtualAddress is not None:
            control_flags |= 0x08
        if self.bvlcDestinationVirtualAddress is not None:
            control_flags |= 0x04
        if self.bvlcDestinationOptions:
            control_flags |= 0x02
        if self.bvlcDataOptions:
            control_flags |= 0x01
        self.bvlcControlFlags = control_flags

        pdu.put(control_flags)
        pdu.put_short(self.bvlcMessageID)

        if self.bvlcOriginatingVirtualAddress is not None:
            pdu.put_data(self.bvlcOriginatingVirtualAddress.addrAddr)  # type: ignore[arg-type]
        if self.bvlcDestinationVirtualAddress is not None:
            pdu.put_data(self.bvlcDestinationVirtualAddress.addrAddr)  # type: ignore[arg-type]

        # make sure the more options flags are set correctly
        if self.bvlcDestinationOptions:
            for header in self.bvlcDestinationOptions[:-1]:
                header.more_options = True
            self.bvlcDestinationOptions[-1].more_options = False
        if self.bvlcDataOptions:
            for header in self.bvlcDataOptions[:-1]:
                header.more_options = True
            self.bvlcDataOptions[-1].more_options = False

        # destination and data header options
        for header in self.bvlcDestinationOptions:
            header_pdu = header.encode()
            pdu.put_data(header_pdu.pduData)
        for header in self.bvlcDataOptions:
            header_pdu = header.encode()
            pdu.put_data(header_pdu.pduData)

        return pdu

    @classmethod
    def decode(class_, pdu: PDU) -> LPCI:
        """Decode the contents of the PDU and return a LPCI."""
        if _debug:
            LPCI._debug("decode %r %r", class_, pdu)

        lpci = LPCI()
        PCI.update(lpci, pdu)

        lpci.bvlcFunction = pdu.get()

        control_flags = pdu.get()
        has_originating_virtual_address = control_flags & 0x08
        has_destination_virtual_address = control_flags & 0x04
        has_destination_options = control_flags & 0x02
        has_data_options = control_flags & 0x01
        lpci.bvlcControlFlags = control_flags

        lpci.bvlcMessageID = pdu.get_short()

        if has_originating_virtual_address:
            lpci.bvlcOriginatingVirtualAddress = VirtualAddress(pdu.get_data(6))
        if has_destination_virtual_address:
            lpci.bvlcDestinationVirtualAddress = VirtualAddress(pdu.get_data(6))

        # each list runs until an option without the 'More Options' flag, a
        # list cut short raises a DecodingError from HeaderOption.decode()
        if has_destination_options:
            while True:
                header = HeaderOption.decode(pdu)
                lpci.bvlcDestinationOptions.append(header)
                if not header.more_options:
                    break

        if has_data_options:
            while True:
                header = HeaderOption.decode(pdu)
                lpci.bvlcDataOptions.append(header)
                if not header.more_options:
                    break

        return lpci

    def lpci_contents(
        self,
        use_dict: Optional[Dict[str, Any]] = None,
        *,
        as_class: Union[Callable[[], Dict[str, Any]]] = dict,
        include_data: Optional[bool] = True,
    ) -> Dict[str, Any]:
        """Return the contents of an object as a dict."""
        if _debug:
            LPCI._debug("lpci_contents use_dict=%r as_class=%r", use_dict, as_class)

        # make/extend the dictionary of content
        if use_dict is None:
            use_dict = as_class()

        # skip over fields that aren't set
        for k in ("bvlcFunction", "bvlcControlFlags", "bvlcMessageID"):
            v = getattr(self, k, None)
            if v is not None:
                use_dict[k] = v
        for k in ("bvlcOriginatingVirtualAddress", "bvlcDestinationVirtualAddress"):
            v = getattr(self, k, None)
            if v is not None:
                use_dict[k] = str(v)

        use_dict["bvlcDestinationOptions"] = [
            option.dict_contents(as_class=as_class, include_data=include_data)
            for option in self.bvlcDestinationOptions
        ]
        use_dict["bvlcDataOptions"] = [
            option.dict_contents(
                as_class=as_class, include_data=include_data, data_option=True
            )
            for option in self.bvlcDataOptions
        ]

        # return what we built/updated
        return use_dict


#
#   LPDU
#


@bacpypes_debugging
class LPDU(LPCI, PDUData):
    """
    Link Layer Protocol Data Unit
    """

    def __init__(self, *args, **kwargs) -> None:
        if _debug:
            LPDU._debug("__init__ %r %r", args, kwargs)
        LPCI.__init__(self, **kwargs)
        PDUData.__init__(self, *args)

    def encode(self) -> PDU:
        if _debug:
            LPDU._debug("encode")

        # encode the header
        pdu = LPCI.encode(self)
        PCI.update(pdu, self)
        pdu.put_data(self.pduData)
        if _debug:
            LPDU._debug("    - pdu: %r", pdu)

        return pdu

    @classmethod
    def decode(class_, pdu: PDU) -> LPDU:
        if _debug:
            LPDU._debug("decode %r %r", class_, pdu)

        # decode the header
        lpci = LPCI.decode(pdu)
        if _debug:
            LPDU._debug("    - lpci: %r", lpci)

        lpdu = LPDU()
        LPCI.update(lpdu, lpci)
        lpdu.put_data(pdu.pduData)
        if _debug:
            LPDU._debug("    - lpdu: %r", lpdu)

        return lpdu

    def lpdu_contents(
        self,
        use_dict: Optional[Dict[str, Any]] = None,
        *,
        as_class: Union[Callable[[], Dict[str, Any]]] = dict,
        include_data: Optional[bool] = True,
    ) -> dict:
        return PDUData.pdudata_contents(
            self, use_dict=use_dict, as_class=as_class, include_data=include_data
        )

    def dict_contents(
        self,
        use_dict: Optional[Dict[str, Any]] = None,
        *,
        as_class: Union[Callable[[], Dict[str, Any]]] = dict,
        include_data: Optional[bool] = True,
    ) -> dict:
        """Return the contents of an object as a dict."""
        if _debug:
            LPDU._debug("dict_contents use_dict=%r as_class=%r", use_dict, as_class)

        # make/extend the dictionary of content
        if use_dict is None:
            use_dict = as_class()

        # call the parent classes
        self.lpci_contents(
            use_dict=use_dict, as_class=as_class, include_data=include_data
        )
        self.lpdu_contents(
            use_dict=use_dict, as_class=as_class, include_data=include_data
        )

        # return what we built/updated
        return use_dict

    debug_contents = DebugContents.debug_contents  # type: ignore[assignment]


#
#   BVLLCodec
#


@bacpypes_debugging
class BVLLCodec(Client[PDU], Server[LPDU]):
    _debug: Callable[..., None]

    def __init__(self, cid=None, sid=None) -> None:
        if _debug:
            BVLLCodec._debug("__init__ cid=%r sid=%r", cid, sid)
        Client.__init__(self, cid)
        Server.__init__(self, sid)

    async def indication(self, lpdu: LPDU) -> None:
        if _debug:
            BVLLCodec._debug("indication %r", lpdu)

        # encode it as a PDU
        pdu: PDU = lpdu.encode()
        if _debug:
            BVLLCodec._debug("    - pdu: %r", pdu)

        # send it downstream
        await self.request(pdu)

    async def confirmation(self, pdu: PDU) -> None:
        if _debug:
            BVLLCodec._debug("confirmation %r", pdu)

        # decode the header
        lpci = LPCI.decode(pdu)

        # find the appropriate LPDU subclass
        try:
            lpdu_class = pdu_types[lpci.bvlcFunction]
        except KeyError:
            raise BVLCDecodingError(
                f"unrecognized BVLL function: {lpci.bvlcFunction}",
                ErrorCode.bvlcFunctionUnknown,
            )
        if _debug:
            BVLLCodec._debug("    - lpdu_class: %r", lpdu_class)

        # ask the subclass to decode the rest of the pdu
        lpdu = lpdu_class.decode(pdu)
        LPCI.update(lpdu, lpci)
        if _debug:
            BVLLCodec._debug("    - lpdu: %r", lpdu)

        # send it upstream
        await self.response(lpdu)


#
#   key_value_contents
#


@bacpypes_debugging
def key_value_contents(use_dict=None, as_class=dict, key_values=()):
    """
    Update the contents of a dictionary with the keys and values that
    are not None, and if the value as a dict_contents() function then
    call it for nested details.
    """
    if _debug:
        key_value_contents._debug(
            "key_value_contents use_dict=%r as_class=%r key_values=%r",
            use_dict,
            as_class,
            key_values,
        )

    # make/extend the dictionary of content
    if use_dict is None:
        use_dict = as_class()

    # loop through the values and save them
    for k, v in key_values:
        if v is not None:
            if hasattr(v, "dict_contents"):
                v = v.dict_contents(as_class=as_class)
            use_dict.__setitem__(k, v)

    # return what we built/updated
    return use_dict


def decode_utf8(data: bytearray, name: str) -> str:
    """Decode a UTF-8 payload field, invalid octets are a DecodingError."""
    try:
        return bytes(data).decode("utf-8")
    except UnicodeDecodeError as err:
        raise BVLCDecodingError(
            f"invalid UTF-8 in {name}: {err}", ErrorCode.parameterOutOfRange
        ) from None


#
#   Result
#


@register_bvlpdu_type
class Result(LPDU):
    _debug: Callable[..., None]
    _debug_contents: Tuple[str, ...] = (
        "result_function",
        "result_code",
        "error_header_marker",
        "error_class",
        "error_code",
        "error_details",
    )

    bvlcFunction = LPCI.result

    result_function: int
    result_code: int
    error_header_marker: int
    error_class: ErrorClass
    error_code: ErrorCode
    error_details: str

    def __init__(
        self,
        result_function: int,
        result_code: int,
        error_header_marker: int = 0,
        error_class: Optional[ErrorClass] = None,
        error_code: Optional[ErrorCode] = None,
        error_details: str = "",
        *args,
        **kwargs,
    ) -> None:
        if _debug:
            Result._debug("__init__ %r %r", args, kwargs)
        LPDU.__init__(self, *args, **kwargs)

        self.result_function = result_function
        self.result_code = result_code
        if result_code == 0x00:  # ACK
            if error_class is not None:
                raise RuntimeError(
                    f"invalid error_class parameter with ACK: {error_class}"
                )
            if error_code is not None:
                raise RuntimeError(
                    f"invalid error_code parameter with ACK: {error_code}"
                )
        elif result_code == 0x01:  # NACK
            self.error_header_marker = error_header_marker

            if error_class is None:
                raise RuntimeError("error_class parameter required")
            self.error_class = error_class

            if error_code is None:
                raise RuntimeError("error_code parameter required")
            self.error_code = error_code

            self.error_details = error_details
        else:
            raise RuntimeError(f"invalid result code: {result_code}")

    def encode(self) -> PDU:
        if _debug:
            Result._debug("encode")

        pdu = LPCI.encode(self)
        pdu.put(self.result_function)
        pdu.put(self.result_code)

        if self.result_code:
            pdu.put(self.error_header_marker)
            pdu.put_short(self.error_class)
            pdu.put_short(self.error_code)
            pdu.put_data(self.error_details.encode("utf-8"))

        return pdu

    @classmethod
    def decode(class_, pdu: PDU) -> LPDU:  # type: ignore[override]
        if _debug:
            Result._debug("decode %r", pdu)

        result_function = pdu.get()
        result_code = pdu.get()
        if result_code == 0x00:  # ACK
            return Result(result_function=result_function, result_code=result_code)

        elif result_code == 0x01:  # NACK
            error_header_marker = pdu.get()
            error_class = ErrorClass(pdu.get_short())
            error_code = ErrorCode(pdu.get_short())

            error_details = decode_utf8(pdu.get_data(len(pdu.pduData)), "Error Details")

            return Result(
                result_function=result_function,
                result_code=result_code,
                error_header_marker=error_header_marker,
                error_class=error_class,
                error_code=error_code,
                error_details=error_details,
            )
        else:
            raise BVLCDecodingError(
                f"invalid result code: {result_code}", ErrorCode.parameterOutOfRange
            )

    def lpdu_contents(
        self,
        use_dict: Optional[Dict[str, Any]] = None,
        *,
        as_class: Union[Callable[[], Dict[str, Any]]] = dict,
        include_data: Optional[bool] = True,
    ):
        """Return the contents of an object as a dict."""
        key_values: Tuple[Tuple[str, Any], ...] = (
            ("result_function", self.result_function),
            ("result_code", self.result_code),
        )
        if self.result_code:
            key_values += (
                ("error_header_marker", self.error_header_marker),
                ("error_class", str(ErrorClass(self.error_class))),
                ("error_code", str(ErrorCode(self.error_code))),
                ("error_details", self.error_details),
            )
        return key_value_contents(
            use_dict=use_dict, as_class=as_class, key_values=key_values
        )


#
#   EncapsulatedNPDU
#


@register_bvlpdu_type
class EncapsulatedNPDU(LPDU):
    _debug: Callable[..., None]
    _debug_contents: Tuple[str, ...] = ()

    bvlcFunction = LPCI.encapsulatedNPDU

    def __init__(self, *args, **kwargs) -> None:
        if _debug:
            EncapsulatedNPDU._debug("__init__ %r %r", args, kwargs)
        LPDU.__init__(self, *args, **kwargs)

    def encode(self) -> PDU:
        if _debug:
            EncapsulatedNPDU._debug("encode")

        pdu = LPCI.encode(self)
        pdu.put_data(self.pduData)

        return pdu

    @classmethod
    def decode(class_, pdu: PDU) -> LPDU:  # type: ignore[override]
        if _debug:
            EncapsulatedNPDU._debug("decode %r", pdu)

        lpdu = EncapsulatedNPDU()
        lpdu.put_data(pdu.get_data(len(pdu.pduData)))

        return lpdu

    def lpdu_contents(
        self,
        use_dict: Optional[Dict[str, Any]] = None,
        *,
        as_class: Union[Callable[[], Dict[str, Any]]] = dict,
        include_data: Optional[bool] = True,
    ):
        """Return the contents of an object as a dict."""
        return PDUData.pdudata_contents(
            self, use_dict=use_dict, as_class=as_class, include_data=include_data
        )


#
#   AddressResolution
#


@register_bvlpdu_type
class AddressResolution(LPDU):
    bvlcFunction = LPCI.addressResolution

    @classmethod
    def decode(class_, pdu: PDU) -> LPDU:  # type: ignore[override]
        if _debug:
            AddressResolution._debug("decode %r", pdu)

        return AddressResolution()


#
#   AddressResolutionACK
#


@register_bvlpdu_type
class AddressResolutionACK(LPDU):
    _debug: Callable[..., None]
    _debug_contents: Tuple[str, ...] = ("websocket_uris",)

    bvlcFunction = LPCI.addressResolutionACK

    websocket_uris: str

    def __init__(self, websocket_uris: str = "", *args, **kwargs) -> None:
        if _debug:
            AddressResolutionACK._debug(
                "__init__ %r %r %r", websocket_uris, args, kwargs
            )
        LPDU.__init__(self, *args, **kwargs)

        self.websocket_uris = websocket_uris

    def encode(self) -> PDU:
        if _debug:
            AddressResolutionACK._debug("encode")

        pdu = LPCI.encode(self)
        pdu.put_data(self.websocket_uris.encode("utf-8"))

        return pdu

    @classmethod
    def decode(class_, pdu: PDU) -> LPDU:  # type: ignore[override]
        if _debug:
            AddressResolutionACK._debug("decode %r", pdu)

        lpdu = AddressResolutionACK()

        lpdu.websocket_uris = decode_utf8(
            pdu.get_data(len(pdu.pduData)), "WebSocket-URIs"
        )

        return lpdu

    def lpdu_contents(
        self,
        use_dict: Optional[Dict[str, Any]] = None,
        *,
        as_class: Union[Callable[[], Dict[str, Any]]] = dict,
        include_data: Optional[bool] = True,
    ):
        """Return the contents of an object as a dict."""
        return key_value_contents(
            use_dict=use_dict,
            as_class=as_class,
            key_values=(("websocket_uris", self.websocket_uris),),
        )


#
#   Advertisement
#


@register_bvlpdu_type
class Advertisement(LPDU):
    _debug: Callable[..., None]
    _debug_contents: Tuple[str, ...] = (
        "hub_connection_status",
        "accept_direct_connections",
        "maximum_bvlc_length",
        "maximum_npdu_length",
    )

    bvlcFunction = LPCI.advertisement

    hub_connection_status: int
    accept_direct_connections: int
    maximum_bvlc_length: int
    maximum_npdu_length: int

    def __init__(
        self,
        hub_connection_status: int,
        accept_direct_connections: int,
        maximum_bvlc_length: int,
        maximum_npdu_length: int,
        *args,
        **kwargs,
    ) -> None:
        if _debug:
            Advertisement._debug(
                "__init__ %r %r %r %r %r %r",
                hub_connection_status,
                accept_direct_connections,
                maximum_bvlc_length,
                maximum_npdu_length,
                args,
                kwargs,
            )
        LPDU.__init__(self, *args, **kwargs)

        self.hub_connection_status = hub_connection_status
        self.accept_direct_connections = accept_direct_connections
        self.maximum_bvlc_length = maximum_bvlc_length
        self.maximum_npdu_length = maximum_npdu_length

    def encode(self) -> PDU:
        if _debug:
            Advertisement._debug("encode")

        pdu = LPCI.encode(self)
        pdu.put(self.hub_connection_status)
        pdu.put(self.accept_direct_connections)
        pdu.put_short(self.maximum_bvlc_length)
        pdu.put_short(self.maximum_npdu_length)

        return pdu

    @classmethod
    def decode(class_, pdu: PDU) -> LPDU:  # type: ignore[override]
        if _debug:
            Advertisement._debug("decode %r", pdu)

        hub_connection_status = pdu.get()
        accept_direct_connections = pdu.get()
        maximum_bvlc_length = pdu.get_short()
        maximum_npdu_length = pdu.get_short()

        return Advertisement(
            hub_connection_status=hub_connection_status,
            accept_direct_connections=accept_direct_connections,
            maximum_bvlc_length=maximum_bvlc_length,
            maximum_npdu_length=maximum_npdu_length,
        )

    def lpdu_contents(
        self,
        use_dict: Optional[Dict[str, Any]] = None,
        *,
        as_class: Union[Callable[[], Dict[str, Any]]] = dict,
        include_data: Optional[bool] = True,
    ):
        """Return the contents of an object as a dict."""
        return key_value_contents(
            use_dict=use_dict,
            as_class=as_class,
            key_values=(
                ("hub_connection_status", self.hub_connection_status),
                ("accept_direct_connections", self.accept_direct_connections),
                ("maximum_bvlc_length", self.maximum_bvlc_length),
                ("maximum_npdu_length", self.maximum_npdu_length),
            ),
        )


#
#   AdvertisementSolicitation
#


@register_bvlpdu_type
class AdvertisementSolicitation(LPDU):
    bvlcFunction = LPCI.advertisementSolicitation

    @classmethod
    def decode(class_, pdu: PDU) -> LPDU:  # type: ignore[override]
        if _debug:
            AdvertisementSolicitation._debug("decode %r", pdu)

        return AdvertisementSolicitation()


#
#   ConnectRequest
#


@register_bvlpdu_type
class ConnectRequest(LPDU):
    _debug: Callable[..., None]
    _debug_contents: Tuple[str, ...] = (
        "vmac_address",
        "device_uuid",
        "maximum_bvlc_length",
        "maximum_npdu_length",
    )

    bvlcFunction = LPCI.connectRequest

    vmac_address: VirtualAddress
    device_uuid: UUID
    maximum_bvlc_length: int
    maximum_npdu_length: int

    def __init__(
        self,
        vmac_address: VirtualAddress,
        device_uuid: UUID,
        maximum_bvlc_length: int,
        maximum_npdu_length: int,
        *args,
        **kwargs,
    ) -> None:
        if _debug:
            ConnectRequest._debug(
                "__init__ %r %r %r %r %r %r",
                vmac_address,
                device_uuid,
                maximum_bvlc_length,
                maximum_npdu_length,
                args,
                kwargs,
            )
        LPDU.__init__(self, *args, **kwargs)

        if not isinstance(vmac_address, VirtualAddress):
            raise TypeError("vmac_address")
        if len(vmac_address.addrAddr) != 6:  # type: ignore[arg-type]
            raise ValueError("vmac_address length")
        self.vmac_address = vmac_address

        if not isinstance(device_uuid, UUID):
            raise TypeError("device_uuid")
        self.device_uuid = device_uuid

        self.maximum_bvlc_length = maximum_bvlc_length
        self.maximum_npdu_length = maximum_npdu_length

    def encode(self) -> PDU:
        if _debug:
            ConnectRequest._debug("encode")

        pdu = LPCI.encode(self)
        pdu.put_data(self.vmac_address.addrAddr)  # type: ignore[arg-type]
        pdu.put_data(self.device_uuid.bytes)
        pdu.put_short(self.maximum_bvlc_length)
        pdu.put_short(self.maximum_npdu_length)

        return pdu

    @classmethod
    def decode(class_, pdu: PDU) -> LPDU:  # type: ignore[override]
        if _debug:
            ConnectRequest._debug("decode %r", pdu)

        vmac_address = VirtualAddress(pdu.get_data(6))
        device_uuid = UUID(bytes=bytes(pdu.get_data(16)))
        maximum_bvlc_length = pdu.get_short()
        maximum_npdu_length = pdu.get_short()

        return ConnectRequest(
            vmac_address=vmac_address,
            device_uuid=device_uuid,
            maximum_bvlc_length=maximum_bvlc_length,
            maximum_npdu_length=maximum_npdu_length,
        )

    def lpdu_contents(
        self,
        use_dict: Optional[Dict[str, Any]] = None,
        *,
        as_class: Union[Callable[[], Dict[str, Any]]] = dict,
        include_data: Optional[bool] = True,
    ):
        """Return the contents of an object as a dict."""
        return key_value_contents(
            use_dict=use_dict,
            as_class=as_class,
            key_values=(
                ("vmac_address", str(self.vmac_address)),
                ("device_uuid", str(self.device_uuid)),
                ("maximum_bvlc_length", self.maximum_bvlc_length),
                ("maximum_npdu_length", self.maximum_npdu_length),
            ),
        )


#
#   ConnectAccept
#


@register_bvlpdu_type
class ConnectAccept(LPDU):
    _debug: Callable[..., None]
    _debug_contents: Tuple[str, ...] = (
        "vmac_address",
        "device_uuid",
        "maximum_bvlc_length",
        "maximum_npdu_length",
    )

    bvlcFunction = LPCI.connectAccept

    vmac_address: VirtualAddress
    device_uuid: UUID
    maximum_bvlc_length: int
    maximum_npdu_length: int

    def __init__(
        self,
        vmac_address: VirtualAddress,
        device_uuid: UUID,
        maximum_bvlc_length: int,
        maximum_npdu_length: int,
        *args,
        **kwargs,
    ) -> None:
        if _debug:
            ConnectAccept._debug(
                "__init__ %r %r %r %r %r %r",
                vmac_address,
                device_uuid,
                maximum_bvlc_length,
                maximum_npdu_length,
                args,
                kwargs,
            )
        LPDU.__init__(self, *args, **kwargs)

        if not isinstance(vmac_address, VirtualAddress):
            raise TypeError("vmac_address")
        if len(vmac_address.addrAddr) != 6:  # type: ignore[arg-type]
            raise ValueError("vmac_address length")
        self.vmac_address = vmac_address

        if not isinstance(device_uuid, UUID):
            raise TypeError("device_uuid")
        self.device_uuid = device_uuid

        self.maximum_bvlc_length = maximum_bvlc_length
        self.maximum_npdu_length = maximum_npdu_length

    def encode(self) -> PDU:
        if _debug:
            ConnectAccept._debug("encode")

        pdu = LPCI.encode(self)
        pdu.put_data(self.vmac_address.addrAddr)  # type: ignore[arg-type]
        pdu.put_data(self.device_uuid.bytes)
        pdu.put_short(self.maximum_bvlc_length)
        pdu.put_short(self.maximum_npdu_length)

        return pdu

    @classmethod
    def decode(class_, pdu: PDU) -> LPDU:  # type: ignore[override]
        if _debug:
            ConnectAccept._debug("decode %r", pdu)

        vmac_address = VirtualAddress(pdu.get_data(6))
        device_uuid = UUID(bytes=bytes(pdu.get_data(16)))
        maximum_bvlc_length = pdu.get_short()
        maximum_npdu_length = pdu.get_short()

        return ConnectAccept(
            vmac_address=vmac_address,
            device_uuid=device_uuid,
            maximum_bvlc_length=maximum_bvlc_length,
            maximum_npdu_length=maximum_npdu_length,
        )

    def lpdu_contents(
        self,
        use_dict: Optional[Dict[str, Any]] = None,
        *,
        as_class: Union[Callable[[], Dict[str, Any]]] = dict,
        include_data: Optional[bool] = True,
    ):
        """Return the contents of an object as a dict."""
        return key_value_contents(
            use_dict=use_dict,
            as_class=as_class,
            key_values=(
                ("vmac_address", str(self.vmac_address)),
                ("device_uuid", str(self.device_uuid)),
                ("maximum_bvlc_length", self.maximum_bvlc_length),
                ("maximum_npdu_length", self.maximum_npdu_length),
            ),
        )


#
#   DisconnectRequest
#


@register_bvlpdu_type
class DisconnectRequest(LPDU):
    bvlcFunction = LPCI.disconnectRequest

    @classmethod
    def decode(class_, pdu: PDU) -> LPDU:  # type: ignore[override]
        if _debug:
            DisconnectRequest._debug("decode %r", pdu)

        return DisconnectRequest()


#
#   DisconnectACK
#


@register_bvlpdu_type
class DisconnectACK(LPDU):
    bvlcFunction = LPCI.disconnectACK

    @classmethod
    def decode(class_, pdu: PDU) -> LPDU:  # type: ignore[override]
        if _debug:
            DisconnectACK._debug("decode %r", pdu)

        return DisconnectACK()


#
#   HeartbeatRequest
#


@register_bvlpdu_type
class HeartbeatRequest(LPDU):
    bvlcFunction = LPCI.heartbeatRequest

    @classmethod
    def decode(class_, pdu: PDU) -> LPDU:  # type: ignore[override]
        if _debug:
            HeartbeatRequest._debug("decode %r", pdu)

        return HeartbeatRequest()


#
#   HeartbeatACK
#


@register_bvlpdu_type
class HeartbeatACK(LPDU):
    bvlcFunction = LPCI.heartbeatACK

    @classmethod
    def decode(class_, pdu: PDU) -> LPDU:  # type: ignore[override]
        if _debug:
            HeartbeatACK._debug("decode %r", pdu)

        return HeartbeatACK()


#
#   proprietaryMessage
#


@register_bvlpdu_type
class ProprietaryMessage(LPDU):
    _debug: Callable[..., None]
    _debug_contents: Tuple[str, ...] = (
        "vendor_identifier",
        "proprietary_function",
    )

    bvlcFunction = LPCI.proprietaryMessage

    vendor_identifier: int
    proprietary_function: int

    def __init__(
        self, vendor_identifier: int, proprietary_function: int, *args, **kwargs
    ) -> None:
        if _debug:
            ProprietaryMessage._debug("__init__ %r %r", args, kwargs)
        LPDU.__init__(self, *args, **kwargs)

        self.vendor_identifier = vendor_identifier
        self.proprietary_function = proprietary_function

    def encode(self) -> PDU:
        if _debug:
            ProprietaryMessage._debug("encode")

        pdu = LPCI.encode(self)
        pdu.put_short(self.vendor_identifier)
        pdu.put(self.proprietary_function)
        pdu.put_data(self.pduData)

        return pdu

    @classmethod
    def decode(class_, pdu: PDU) -> LPDU:  # type: ignore[override]
        if _debug:
            ProprietaryMessage._debug("decode %r", pdu)

        vendor_identifier = pdu.get_short()
        proprietary_function = pdu.get()
        proprietary_data = pdu.get_data(len(pdu.pduData))

        return ProprietaryMessage(
            vendor_identifier,
            proprietary_function,
            proprietary_data,
        )

    def lpdu_contents(
        self,
        use_dict: Optional[Dict[str, Any]] = None,
        *,
        as_class: Union[Callable[[], Dict[str, Any]]] = dict,
        include_data: Optional[bool] = True,
    ):
        """Return the contents of an object as a dict."""
        use_dict = key_value_contents(
            use_dict=use_dict,
            as_class=as_class,
            key_values=(
                ("vendor_identifier", self.vendor_identifier),
                ("proprietary_function", self.proprietary_function),
            ),
        )
        return PDUData.pdudata_contents(
            self, use_dict=use_dict, as_class=as_class, include_data=include_data
        )
