"""
Test Application.from_json() with Vendor Classes
------------------------------------------------

Regression tests for #98: a vendor that doesn't register a network port
class got the standard NetworkPortObject, which describes a port but has
no link layer, so the application silently couldn't communicate.  Also the
object type of a proprietary object can be given by name or number in both
the object identifier and the object type property.
"""

import itertools
import logging

import pytest

from bacpypes3.app import Application, _local_object_class
from bacpypes3.basetypes import PropertyIdentifier
from bacpypes3.local import device as local_device
from bacpypes3.local import networkport as local_networkport
from bacpypes3.local.object import _Object
from bacpypes3.object import CalendarObject
from bacpypes3.object import NetworkPortObject as StandardNetworkPortObject
from bacpypes3.primitivedata import Integer, ObjectType
from bacpypes3.vendor import VendorInfo, get_vendor_info
from bacpypes3.vlan import VirtualNetwork

# a vendor that registers nothing, like the one in #98
UNREGISTERED_VENDOR = 9801
VendorInfo(UNREGISTERED_VENDOR)

# a vendor with a proprietary object type
CUSTOM_VENDOR = 9802


class ProprietaryObjectType(ObjectType):
    custom_object = 128


class ProprietaryPropertyIdentifier(PropertyIdentifier):
    custom_property = 512


custom_vendor_info = VendorInfo(
    CUSTOM_VENDOR, ProprietaryObjectType, ProprietaryPropertyIdentifier
)


class ProprietaryObject(_Object):
    _vendor_id = CUSTOM_VENDOR
    objectType: ProprietaryObjectType = ProprietaryObjectType("custom_object")
    custom_property: Integer


# a vendor with its own Device Object class
DEVICE_VENDOR = 9806
VendorInfo(DEVICE_VENDOR)


class VendorDeviceObject(local_device.DeviceObject):
    _vendor_id = DEVICE_VENDOR


_network_counter = itertools.count(1)


def _device(vendor_identifier: int) -> dict:
    return {
        "object-identifier": "device,98",
        "object-name": "Device-98",
        "max-apdu-length-accepted": 1024,
        "segmentation-supported": "no-segmentation",
        "vendor-identifier": vendor_identifier,
    }


def _port() -> dict:
    network_name = f"from-json-vendor-{next(_network_counter)}"
    VirtualNetwork(network_name)
    return {
        "object-identifier": "network-port,1",
        "object-name": "NetworkPort-1",
        "mac-address": "0x01",
        "network-interface-name": network_name,
        "network-type": "virtual",
        "protocol-level": "bacnet-application",
    }


def _custom(object_type, object_identifier) -> dict:
    obj = {
        "object-identifier": object_identifier,
        "object-name": "Custom-12",
        # attr_to_asn1() only hyphenates camelCase names
        "custom_property": 3,
    }
    if object_type is not None:
        obj["object-type"] = object_type
    return obj


async def test_unregistered_vendor_gets_local_classes():
    app = Application.from_json([_device(UNREGISTERED_VENDOR), _port()])
    try:
        assert isinstance(app.device_object, local_device.DeviceObject)
        network_port = app.get_object_name("NetworkPort-1")
        assert isinstance(network_port, local_networkport.NetworkPortObject)
        assert len(app.link_layers) == 1
    finally:
        app.close()


async def test_vendor_device_object():
    # the Device Object class the vendor registered comes first
    app = Application.from_json([_device(DEVICE_VENDOR)])
    try:
        assert type(app.device_object) is VendorDeviceObject
        assert app.device_object.vendorIdentifier == DEVICE_VENDOR
    finally:
        app.close()


def test_local_object_class():
    unregistered = get_vendor_info(UNREGISTERED_VENDOR)

    # the bacpypes3.local implementation when the vendor has none
    assert (
        _local_object_class(unregistered, ObjectType.networkPort)
        is local_networkport.NetworkPortObject
    )
    # the standard class when there's no local implementation
    assert _local_object_class(unregistered, ObjectType.calendar) is CalendarObject
    # what the vendor registered comes first
    assert (
        _local_object_class(custom_vendor_info, ProprietaryObjectType.custom_object)
        is ProprietaryObject
    )


@pytest.mark.parametrize(
    "object_type, object_identifier",
    [
        (None, "custom_object,12"),
        (None, "128,12"),
        ("custom_object", "custom_object,12"),
        ("custom_object", "128,12"),
        ("128", "128,12"),
        (128, "128,12"),
        (128, "custom_object,12"),
    ],
)
async def test_proprietary_object_type_name_or_number(object_type, object_identifier):
    app = Application.from_json(
        [_device(CUSTOM_VENDOR), _port(), _custom(object_type, object_identifier)]
    )
    try:
        obj = app.get_object_name("Custom-12")
        assert isinstance(obj, ProprietaryObject)
        object_type, instance = obj.objectIdentifier
        assert (int(object_type), instance) == (128, 12)
        assert str(object_type) == "custom_object"
        assert obj.custom_property == 3
    finally:
        app.close()


@pytest.mark.parametrize(
    "objects, message",
    [
        (
            [{"object-identifier": "binary-value,1", "object-type": "analog-value"}],
            "mismatched object type",
        ),
        ([_custom(129, "custom_object,12")], "mismatched object type"),
        ([_custom(None, "custom-thing,12")], "unknown object type"),
        ([_custom("custom-thing", "128,12")], "unknown object type"),
    ],
)
def test_object_type_errors(objects, message):
    with pytest.raises(RuntimeError, match=message):
        Application.from_json([_device(CUSTOM_VENDOR), *objects])


async def test_standard_network_port_warns(caplog):
    app = Application.from_json([_device(UNREGISTERED_VENDOR)])
    try:
        port = StandardNetworkPortObject(
            objectIdentifier=("network-port", 2),
            objectName="NetworkPort-2",
            networkType="virtual",
            protocolLevel="bacnet-application",
        )
        with caplog.at_level(logging.WARNING, logger="bacpypes3.app.Application"):
            app.add_object(port)
        assert "has no link layer" in caplog.text
        assert app.link_layers == {}
    finally:
        app.close()
