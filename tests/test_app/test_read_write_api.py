#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Test read_property(), write_property() API
------------------------------------------
"""

import asyncio
import unittest
import pytest

from bacpypes3.debugging import bacpypes_debugging, ModuleLogger

from bacpypes3.errors import AbortOther
from bacpypes3.pdu import Address
from bacpypes3.primitivedata import (
    Unsigned,
    ObjectType,
    ObjectIdentifier,
    PropertyIdentifier,
)
from bacpypes3.basetypes import (
    DeviceStatus,
    ErrorClass,
    ErrorCode,
    PropertyReference,
)
from bacpypes3.constructeddata import Any
from bacpypes3.apdu import (
    APDU,
    ReadPropertyRequest,
    WritePropertyRequest,
    ReadPropertyMultipleRequest,
    ReadAccessSpecification,
)
from bacpypes3.app import Application
from bacpypes3.local.analog import AnalogValueObject
from bacpypes3.local.device import DeviceObject

# some debugging
_debug = 0
_log = ModuleLogger(globals())


@bacpypes_debugging
class MatchApplication(Application):
    """
    Instances of this class are used to match a request.
    """

    def __init__(self, match_apdu: APDU, *args, **kwds):
        if _debug:
            MatchApplication.debug("__init__ %r", match_apdu)

        self.match_apdu = match_apdu

        return super().__init__(*args, **kwds)

    def request(self, apdu: APDU) -> asyncio.Future:
        """
        Trap the request call to see if it matches the one we are looking for.
        """
        if _debug:
            MatchApplication.debug("request %r", apdu)

        assert apdu == self.match_apdu

        future = asyncio.Future()
        future.set_result(AbortOther())
        return future


@bacpypes_debugging
class TestReadPropertyAPI:
    @pytest.mark.asyncio
    async def test_read_property_api(self):
        if _debug:
            TestReadPropertyAPI._debug("test_read_property_api")

        # create an application to trap and test the APDU created
        app = MatchApplication(
            ReadPropertyRequest(
                destination=Address("1.2.3.4"),
                objectIdentifier=ObjectIdentifier("device,1"),
                propertyIdentifier=PropertyIdentifier.localTime,
            )
        )
        await app.read_property("1.2.3.4", "device,1", "local-time")
        await app.read_property("1.2.3.4", "device,1", "57")
        await app.read_property("1.2.3.4", "8,1", "local-time")
        app.close()

    @pytest.mark.asyncio
    async def test_read_property_int(self):
        """
        Enumeration class attributes like PropertyIdentifier.localTime are
        plain ints and are accepted like PropertyIdentifier instances.
        """
        if _debug:
            TestReadPropertyAPI._debug("test_read_property_int")

        # create an application to trap and test the APDU created
        app = MatchApplication(
            ReadPropertyRequest(
                destination=Address("1.2.3.4"),
                objectIdentifier=ObjectIdentifier("device,1"),
                propertyIdentifier=PropertyIdentifier.localTime,
            )
        )
        assert not isinstance(PropertyIdentifier.localTime, PropertyIdentifier)
        await app.read_property("1.2.3.4", "device,1", PropertyIdentifier.localTime)
        await app.read_property("1.2.3.4", "device,1", PropertyIdentifier("local-time"))
        app.close()


@bacpypes_debugging
class TestWritePropertyAPI:
    @pytest.mark.asyncio
    async def test_write_property_unsigned(self):
        if _debug:
            TestWritePropertyAPI._debug("test_write_property_unsigned")

        # create an application to trap and test the APDU created
        app = MatchApplication(
            WritePropertyRequest(
                destination=Address("1.2.3.4"),
                objectIdentifier=ObjectIdentifier("device,1"),
                propertyIdentifier=PropertyIdentifier.vendorIdentifier,
                propertyValue=Unsigned(888),
            )
        )
        await app.write_property("1.2.3.4", "device,1", "vendor-identifier", "888")
        await app.write_property(
            "1.2.3.4", "device,1", PropertyIdentifier.vendorIdentifier, "888"
        )
        app.close()

    @pytest.mark.asyncio
    async def test_write_property_enumerated(self):
        if _debug:
            TestWritePropertyAPI._debug("test_write_property_enumerated")

        # create an application to trap and test the APDU created
        app = MatchApplication(
            WritePropertyRequest(
                destination=Address("1.2.3.4"),
                objectIdentifier=ObjectIdentifier("device,1"),
                propertyIdentifier=PropertyIdentifier.systemStatus,
                propertyValue=DeviceStatus("operational"),
            )
        )
        await app.write_property("1.2.3.4", "device,1", "system-status", "operational")
        app.close()


@bacpypes_debugging
class TestReadPropertyMultipleAPI:
    @pytest.mark.asyncio
    async def test_read_property_multiple_api(self):
        if _debug:
            TestReadPropertyMultipleAPI._debug("test_read_property_multiple_api")

        # create an application to trap and test the APDU created
        app = MatchApplication(
            ReadPropertyMultipleRequest(
                destination=Address("1.2.3.4"),
                listOfReadAccessSpecifications=[
                    ReadAccessSpecification(
                        objectIdentifier=ObjectIdentifier("device,1"),
                        listOfPropertyReferences=[
                            PropertyIdentifier.localDate,
                            PropertyIdentifier.localTime,
                        ],
                    )
                ],
            )
        )
        await app.read_property_multiple(
            "1.2.3.4", ("device,1", ("local-date", "local-time"))
        )
        app.close()

    @pytest.mark.asyncio
    async def test_read_property_multiple_forms(self):
        """
        The flat, alternating parameter list and the list of pairs from the
        type annotation build the same request, see issue #145.
        """
        if _debug:
            TestReadPropertyMultipleAPI._debug("test_read_property_multiple_forms")

        # create an application to trap and test the APDU created
        app = MatchApplication(
            ReadPropertyMultipleRequest(
                destination=Address("1.2.3.4"),
                listOfReadAccessSpecifications=[
                    ReadAccessSpecification(
                        objectIdentifier=ObjectIdentifier("analog-input,5"),
                        listOfPropertyReferences=[
                            PropertyIdentifier.objectName,
                        ],
                    ),
                    ReadAccessSpecification(
                        objectIdentifier=ObjectIdentifier("analog-input,6"),
                        listOfPropertyReferences=[
                            PropertyIdentifier.objectName,
                            PropertyIdentifier.presentValue,
                        ],
                    ),
                ],
            )
        )

        # flat, alternating object identifiers and property lists
        await app.read_property_multiple(
            "1.2.3.4",
            [
                "analog-input,5",
                ["object-name"],
                "analog-input,6",
                ["object-name", "present-value"],
            ],
        )
        await app.read_property_multiple(
            "1.2.3.4",
            [
                ObjectIdentifier("analog-input,5"),
                ["object-name"],
                ObjectIdentifier("analog-input,6"),
                ["object-name", "present-value"],
            ],
        )

        # list of (object identifier, property list) pairs
        await app.read_property_multiple(
            "1.2.3.4",
            [
                ("analog-input,5", ["object-name"]),
                ("analog-input,6", ["object-name", "present-value"]),
            ],
        )
        await app.read_property_multiple(
            "1.2.3.4",
            [
                [ObjectIdentifier("analog-input,5"), ["object-name"]],
                (ObjectIdentifier("analog-input,6"), ("object-name", "present-value")),
            ],
        )
        app.close()

    @pytest.mark.asyncio
    async def test_read_property_multiple_single_pair(self):
        """
        A single (object identifier, property list) pair, see issue #145.
        """
        if _debug:
            TestReadPropertyMultipleAPI._debug(
                "test_read_property_multiple_single_pair"
            )

        # create an application to trap and test the APDU created
        app = MatchApplication(
            ReadPropertyMultipleRequest(
                destination=Address("1.2.3.4"),
                listOfReadAccessSpecifications=[
                    ReadAccessSpecification(
                        objectIdentifier=ObjectIdentifier("analog-input,5"),
                        listOfPropertyReferences=[
                            PropertyIdentifier.objectName,
                        ],
                    ),
                ],
            )
        )
        await app.read_property_multiple(
            "1.2.3.4", [("analog-input,5", ["object-name"])]
        )
        app.close()

    @pytest.mark.asyncio
    async def test_read_property_multiple_int(self):
        """
        Enumeration class attributes like PropertyIdentifier.required are
        plain ints and are accepted in the property list.
        """
        if _debug:
            TestReadPropertyMultipleAPI._debug("test_read_property_multiple_int")

        # create an application to trap and test the APDU created
        app = MatchApplication(
            ReadPropertyMultipleRequest(
                destination=Address("1.2.3.4"),
                listOfReadAccessSpecifications=[
                    ReadAccessSpecification(
                        objectIdentifier=ObjectIdentifier("analog-input,5"),
                        listOfPropertyReferences=[
                            PropertyIdentifier.required,
                            PropertyIdentifier.description,
                        ],
                    ),
                ],
            )
        )
        await app.read_property_multiple(
            "1.2.3.4",
            [
                (
                    "analog-input,5",
                    [PropertyIdentifier.required, PropertyIdentifier.description],
                )
            ],
        )
        await app.read_property_multiple(
            "1.2.3.4",
            [("analog-input,5", [PropertyIdentifier.required, "description"])],
        )
        app.close()


class TestReadPropertyMultipleUnknownObject:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("prop", ["presentValue", "all", "required", "optional"])
    async def test_unknown_object_returns_access_error(self, prop):
        """A known object along with an unknown one returns an access error for
        the unknown object."""
        app = Application()
        app.add_object(DeviceObject(objectIdentifier=("device", 1), objectName="dev"))
        app.add_object(
            AnalogValueObject(
                objectIdentifier=("analogValue", 1), objectName="av1", presentValue=1.0
            )
        )
        responses = []

        async def response(apdu):
            responses.append(apdu)

        app.response = response

        await app.do_ReadPropertyMultipleRequest(
            ReadPropertyMultipleRequest(
                listOfReadAccessSpecifications=[
                    ReadAccessSpecification(
                        objectIdentifier=("analogValue", 1),
                        listOfPropertyReferences=[
                            PropertyReference(propertyIdentifier="presentValue")
                        ],
                    ),
                    ReadAccessSpecification(
                        objectIdentifier=("analogValue", 99),
                        listOfPropertyReferences=[
                            PropertyReference(propertyIdentifier=prop)
                        ],
                    ),
                ],
                source=Address("192.0.2.2"),
            )
        )

        assert len(responses) == 1
        known, unknown = responses[0].listOfReadAccessResults
        assert known.listOfResults[0].readResult.propertyValue is not None

        assert len(unknown.listOfResults) == 1
        element = unknown.listOfResults[0]
        assert element.propertyIdentifier == PropertyIdentifier(prop)
        error = element.readResult.propertyAccessError
        assert error.errorClass == ErrorClass.object
        assert error.errorCode == ErrorCode.unknownObject
