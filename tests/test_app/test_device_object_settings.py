"""
Test Device Object Settings
---------------------------

The segmentation and transaction settings of the local device object
(maxApduLengthAccepted, segmentationSupported, maxSegmentsAccepted, ...) must
be used in outgoing requests no matter what order the application stack was
built in, so they match what the application advertises in I-Am (see issue
#7).
"""

from __future__ import annotations

from bacpypes3.apdu import (
    ConfirmedRequestPDU,
    encode_max_apdu_length_accepted,
    encode_max_segments_accepted,
)
from bacpypes3.app import Application
from bacpypes3.appservice import ApplicationServiceAccessPoint, ClientSSM
from bacpypes3.basetypes import Segmentation
from bacpypes3.comm import bind
from bacpypes3.debugging import ModuleLogger
from bacpypes3.local.device import DeviceObject
from bacpypes3.pdu import Address

# some debugging
_debug = 0
_log = ModuleLogger(globals())


def make_device(instance: int = 999, name: str = "issue-7", **kwargs) -> DeviceObject:
    """Build a device object with settings different from all the defaults."""
    settings = dict(
        maxApduLengthAccepted=1476,
        segmentationSupported=Segmentation.segmentedBoth,
        maxSegmentsAccepted=64,
        apduTimeout=6000,
        numberOfApduRetries=5,
        apduSegmentTimeout=2500,
    )
    settings.update(kwargs)
    return DeviceObject(
        objectIdentifier=("device", instance),
        objectName=name,
        vendorIdentifier=999,
        **settings,
    )


def first_segment(asap: ApplicationServiceAccessPoint) -> ConfirmedRequestPDU:
    """Start a client transaction and return the header it would send."""
    ssm = ClientSSM(asap, Address("1.2.3.4"))

    request = ConfirmedRequestPDU(12, 1)
    request.put_data(b"\x00" * 10)
    ssm.set_segmentation_context(request)
    ssm.invokeID = 1
    ssm.segmentSize = ssm.maxApduLengthAccepted
    ssm.segmentCount = 1

    return ssm.get_segment(0)


def assert_device_settings(asap: ApplicationServiceAccessPoint) -> None:
    ssm = ClientSSM(asap, Address("1.2.3.4"))
    assert ssm.maxApduLengthAccepted == 1476
    assert ssm.segmentationSupported == Segmentation.segmentedBoth
    assert ssm.maxSegmentsAccepted == 64
    assert ssm.apduTimeout == 6000
    assert ssm.numberOfApduRetries == 5
    assert ssm.segmentTimeout == 2500

    apdu = first_segment(asap)
    assert apdu.apduMaxResp == encode_max_apdu_length_accepted(1476)
    assert apdu.apduMaxSegs == encode_max_segments_accepted(64)
    assert apdu.apduSA


async def test_asap_built_before_device_added():
    """The ASAP is created without a device object and the device object is
    added to the application afterwards, the way BACpypes stacks are often
    assembled by hand."""
    app = Application()
    app.asap = ApplicationServiceAccessPoint(device_info_cache=app.device_info_cache)
    bind(app, app.asap)

    app.add_object(make_device())
    assert app.asap.device_object is app.device_object
    assert_device_settings(app.asap)


async def test_application_device_object_replaced():
    """The application device object is replaced after the ASAP was given a
    different one."""
    original = make_device(
        instance=1,
        name="original",
        maxApduLengthAccepted=1024,
        segmentationSupported=Segmentation.noSegmentation,
        maxSegmentsAccepted=2,
    )
    app = Application()
    app.asap = ApplicationServiceAccessPoint(original, app.device_info_cache)
    bind(app, app.asap)
    app.add_object(original)

    app.device_object = make_device()
    assert app.asap.device_object is app.device_object
    assert_device_settings(app.asap)


async def test_unbound_asap_uses_its_own_device_object():
    """Without a bound application the device object passed to the ASAP is
    used."""
    device = make_device()
    asap = ApplicationServiceAccessPoint(device)
    assert asap.device_object is device
    assert_device_settings(asap)


async def test_bound_application_without_device_falls_back():
    """When the bound application has no device object yet, the device object
    passed to the ASAP is used."""
    device = make_device()
    app = Application()
    app.asap = ApplicationServiceAccessPoint(device, app.device_info_cache)
    bind(app, app.asap)

    assert app.device_object is None
    assert app.asap.device_object is device
    assert_device_settings(app.asap)


async def test_no_device_object_uses_sap_defaults():
    """With no device object anywhere, the SAP defaults are used."""
    asap = ApplicationServiceAccessPoint()
    assert asap.device_object is None

    ssm = ClientSSM(asap, Address("1.2.3.4"))
    assert ssm.maxApduLengthAccepted == asap.maxApduLengthAccepted
    assert ssm.segmentationSupported == asap.segmentationSupported
    assert ssm.maxSegmentsAccepted == asap.maxSegmentsAccepted
