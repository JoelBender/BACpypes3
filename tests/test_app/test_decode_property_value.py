#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Test decoding property values returned by devices
-------------------------------------------------

When a device returns a value that does not match the datatype of the
property, the error identifies the object and property (issue #42), a
Read Property Multiple request returns the error for that one value rather
than failing all of them, and proprietary objects that return values of a
different datatype (e.g., an object name that is not a character string) are
decoded as the datatype that was returned.
"""

import asyncio

import pytest

from bacpypes3.debugging import bacpypes_debugging, ModuleLogger

from bacpypes3.pdu import Address
from bacpypes3.primitivedata import (
    CharacterString,
    ObjectIdentifier,
    ObjectType,
    OctetString,
    PropertyIdentifier,
    Real,
    Unsigned,
)
from bacpypes3.constructeddata import Any
from bacpypes3.basetypes import (
    DateTime,
    ReadAccessResult,
    ReadAccessResultElement,
    ReadAccessResultElementChoice,
)
from bacpypes3.apdu import APDU, ReadPropertyACK, ReadPropertyMultipleACK
from bacpypes3.errors import InvalidTag
from bacpypes3.object import Object
from bacpypes3.app import Application
from bacpypes3.service.object import decode_property_value
from bacpypes3.vendor import VendorInfo

# some debugging
_debug = 0
_log = ModuleLogger(globals())


# a vendor with a proprietary object type that has the standard object name
# property, which is a CharacterString(_min_length=1)
_vendor_id = 4242


class WidgetObjectType(ObjectType):
    widget = 200


widget_vendor_info = VendorInfo(_vendor_id, WidgetObjectType)


class WidgetObject(Object):
    _vendor_id = _vendor_id
    objectIdentifier: widget_vendor_info.object_identifier
    objectType = WidgetObjectType("widget")


@bacpypes_debugging
class ResponseApplication(Application):
    """
    Instances of this class return a canned response for every request.
    """

    def __init__(self, response: APDU, *args, **kwargs):
        if _debug:
            ResponseApplication._debug("__init__ %r", response)

        # round trip the response so property values are context encoded
        # just like they are when they are received from the network
        self.response = response.__class__.decode(response.encode())

        super().__init__(*args, **kwargs)

    def request(self, apdu: APDU) -> asyncio.Future:
        if _debug:
            ResponseApplication._debug("request %r", apdu)

        future = asyncio.Future()
        future.set_result(self.response)
        return future


def read_access_result(objid, *elements) -> ReadAccessResult:
    """Build a read access result from (property, value) pairs."""
    return ReadAccessResult(
        objectIdentifier=objid,
        listOfResults=[
            ReadAccessResultElement(
                propertyIdentifier=prop,
                readResult=ReadAccessResultElementChoice(propertyValue=value),
            )
            for prop, value in elements
        ],
    )


def context_any(value) -> Any:
    """Return an Any as it would be decoded from a Read Property ACK."""
    ack = ReadPropertyACK(
        objectIdentifier="analog-value,1",
        propertyIdentifier="present-value",
        propertyValue=value,
    )
    return ReadPropertyACK.decode(ack.encode()).propertyValue


class TestLengthMessages:
    def test_character_string_minimum(self):
        with pytest.raises(
            ValueError, match=r"^CharacterString minimum length 1, got 0$"
        ):
            CharacterString(_min_length=1)("")

    def test_character_string_maximum(self):
        with pytest.raises(
            ValueError, match=r"^CharacterString maximum length 3, got 5$"
        ):
            CharacterString(_max_length=3)("abcde")

    def test_octet_string_minimum(self):
        with pytest.raises(ValueError, match=r"^OctetString minimum length 2, got 1$"):
            OctetString(_min_length=2)(b"\x01")

    def test_octet_string_maximum(self):
        with pytest.raises(ValueError, match=r"^OctetString maximum length 1, got 2$"):
            OctetString(_max_length=1)(b"\x01\x02")


class TestDecodePropertyValue:
    def test_success(self):
        value = decode_property_value(
            context_any(Real(1.5)),
            Real,
            ObjectIdentifier("analog-value,1"),
            PropertyIdentifier("present-value"),
        )
        assert value == 1.5

    def test_context_in_message(self):
        with pytest.raises(ValueError) as caught:
            decode_property_value(
                context_any(CharacterString("")),
                CharacterString(_min_length=1),
                ObjectIdentifier("analog-value,1"),
                PropertyIdentifier("object-name"),
            )
        assert str(caught.value) == (
            "analog-value,1 object-name: CharacterString minimum length 1, got 0"
        )

    def test_array_index_in_message(self):
        with pytest.raises(ValueError) as caught:
            decode_property_value(
                context_any(CharacterString("")),
                CharacterString(_min_length=1),
                ObjectIdentifier("multi-state-value,1"),
                PropertyIdentifier("state-text"),
                2,
            )
        assert str(caught.value).startswith("multi-state-value,1 state-text[2]: ")

    def test_standard_object_wrong_type(self):
        # standard objects are not lenient, the exception type is kept
        with pytest.raises(InvalidTag, match=r"^analog-value,1 object-name: "):
            decode_property_value(
                context_any(Unsigned(7)),
                CharacterString(_min_length=1),
                ObjectIdentifier("analog-value,1"),
                PropertyIdentifier("object-name"),
            )

    def test_proprietary_object_wrong_type(self):
        value = decode_property_value(
            context_any(Unsigned(7)),
            CharacterString(_min_length=1),
            ObjectIdentifier((200, 1)),
            PropertyIdentifier("object-name"),
        )
        assert isinstance(value, Unsigned)
        assert value == 7

    def test_proprietary_object_constructed_wrong_type(self):
        # only a single application tagged value can be decoded without
        # knowing the datatype
        with pytest.raises(InvalidTag, match=r"^widget,1 object-name: "):
            decode_property_value(
                context_any(DateTime(date=(124, 5, 14, 2), time=(12, 0, 0, 0))),
                CharacterString(_min_length=1),
                widget_vendor_info.object_identifier("widget,1"),
                PropertyIdentifier("object-name"),
            )

    def test_proprietary_object_length_error(self):
        # right datatype, invalid value, still an error
        with pytest.raises(ValueError, match=r"^widget,1 object-name: "):
            decode_property_value(
                context_any(CharacterString("")),
                CharacterString(_min_length=1),
                widget_vendor_info.object_identifier("widget,1"),
                PropertyIdentifier("object-name"),
            )


@bacpypes_debugging
class TestReadProperty:
    async def test_empty_object_name(self):
        app = ResponseApplication(
            ReadPropertyACK(
                objectIdentifier="analog-input,1",
                propertyIdentifier="object-name",
                propertyValue=CharacterString(""),
            )
        )
        try:
            with pytest.raises(ValueError) as caught:
                await app.read_property("1.2.3.4", "analog-input,1", "object-name")
            assert str(caught.value) == (
                "analog-input,1 object-name: CharacterString minimum length 1, got 0"
            )
        finally:
            app.close()


@bacpypes_debugging
class TestReadPropertyMultiple:
    async def test_one_bad_value(self):
        app = ResponseApplication(
            ReadPropertyMultipleACK(
                listOfReadAccessResults=[
                    read_access_result(
                        "analog-input,1",
                        ("object-name", CharacterString("")),
                        ("present-value", Real(1.5)),
                    ),
                    read_access_result(
                        "analog-input,2",
                        ("object-name", CharacterString("ok")),
                    ),
                ]
            )
        )
        try:
            result = await app.read_property_multiple(
                Address("1.2.3.4"),
                [
                    ("analog-input,1", ["object-name", "present-value"]),
                    ("analog-input,2", ["object-name"]),
                ],
            )
        finally:
            app.close()

        assert len(result) == 3
        objid, prop, index, value = result[0]
        assert (str(objid), str(prop), index) == ("analog-input,1", "object-name", None)
        assert isinstance(value, ValueError)
        assert str(value) == (
            "analog-input,1 object-name: CharacterString minimum length 1, got 0"
        )

        # the other values are still decoded
        assert result[1][3] == 1.5
        assert result[2][3] == "ok"

    async def test_proprietary_object_name(self):
        # a registered proprietary object that returns a non-string name
        app = ResponseApplication(
            ReadPropertyMultipleACK(
                listOfReadAccessResults=[
                    read_access_result(
                        widget_vendor_info.object_identifier("widget,1"),
                        ("object-name", Unsigned(7)),
                    ),
                ]
            )
        )
        try:
            result = await app.read_property_multiple(
                Address("1.2.3.4"),
                [("widget,1", ["object-name"])],
                vendor_info=widget_vendor_info,
            )
        finally:
            app.close()

        assert len(result) == 1
        value = result[0][3]
        assert isinstance(value, Unsigned)
        assert value == 7

    async def test_unregistered_object_type(self):
        # an object type with no registered class used to raise an
        # AttributeError, values are now decoded from their tags
        app = ResponseApplication(
            ReadPropertyMultipleACK(
                listOfReadAccessResults=[
                    read_access_result(
                        ObjectIdentifier((300, 1)),
                        ("object-name", CharacterString("thing")),
                        ("present-value", Real(2.5)),
                        (
                            "description",
                            DateTime(date=(124, 5, 14, 2), time=(12, 0, 0, 0)),
                        ),
                    ),
                ]
            )
        )
        try:
            result = await app.read_property_multiple(
                Address("1.2.3.4"),
                [
                    (
                        ObjectIdentifier((300, 1)),
                        ["object-name", "present-value", "description"],
                    )
                ],
            )
        finally:
            app.close()

        values = [value for _, _, _, value in result]
        assert values[0] == "thing"
        assert isinstance(values[0], CharacterString)
        assert values[1] == 2.5

        # a constructed value cannot be decoded without its datatype
        assert values[2] is None
