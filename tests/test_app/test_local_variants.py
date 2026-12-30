"""
Test the Local Object Variants Chosen by Application.from_json() and
Application.from_rdflib()
--------------------------------------------------------------------

The bacpypes3.local implementations have variants that need properties, a
commandable AnalogValueObjectCmd needs a priority array, the intrinsic
reporting AnalogValueObjectIR needs limits and a notification class, and the
fault detection AnalogValueObjectFD needs fault limits.  The properties of
an object pick the variant so it has the correct behavior.
"""

import asyncio
import logging

import pytest

pytest.importorskip("rdflib")

from rdflib import Graph, URIRef  # noqa: E402

from bacpypes3.app import Application, _select_local_object_class  # noqa: E402
from bacpypes3.basetypes import (  # noqa: E402
    BinaryPV,
    EventState,
    LimitEnable,
    NotifyType,
    PriorityValue,
)
from bacpypes3.json import sequence_to_json  # noqa: E402
from bacpypes3.local import analog, binary  # noqa: E402
from bacpypes3.local.device import DeviceObject  # noqa: E402
from bacpypes3.object import (  # noqa: E402
    AnalogInputObject,
    AnalogValueObject,
    BinaryInputObject,
    BinaryValueObject,
    NotificationClassObject,
)
from bacpypes3.primitivedata import Null, ObjectIdentifier, ObjectType, Real  # noqa: E402
from bacpypes3.rdf.core import BACNET  # noqa: E402
from bacpypes3.rdf.util import element_predicate, sequence_to_graph  # noqa: E402
from bacpypes3.vendor import VendorInfo, get_vendor_info  # noqa: E402

DEVICE_IRI = URIRef("http://example.org/ex/dev")

# a vendor with its own analog value class
VARIANT_VENDOR = 9807
VendorInfo(VARIANT_VENDOR)


class VendorAnalogValueObject(analog.AnalogValueObject):
    _vendor_id = VARIANT_VENDOR


def _priority_array():
    return [PriorityValue(null=Null(())) for _ in range(16)]


def _intrinsic_reporting():
    # the configuration, the status properties are left to the object
    return dict(
        notificationClass=1,
        timeDelay=0,
        highLimit=90.0,
        lowLimit=10.0,
        deadband=1.0,
        limitEnable=LimitEnable([1, 1]),
    )


def _change_of_state():
    # the binary objects alarm on a value rather than on limits
    return dict(notificationClass=1, timeDelay=0, alarmValue="active")


def _bv(**kwargs):
    return BinaryValueObject(
        objectIdentifier="binary-value,1",
        objectName="BV-1",
        presentValue="inactive",
        **kwargs,
    )


def _fault_detection():
    return dict(faultLowLimit=0.0, faultHighLimit=100.0)


def _av(**kwargs):
    return AnalogValueObject(
        objectIdentifier="analog-value,1",
        objectName="AV-1",
        presentValue=Real(50.0),
        units="percent",
        **kwargs,
    )


def _device(vendor_identifier=999):
    return DeviceObject(
        objectIdentifier="device,15",
        objectName="Device-15",
        vendorIdentifier=vendor_identifier,
    )


def _from_json(objects):
    return Application.from_json([sequence_to_json(obj) for obj in objects])


def _from_rdflib(objects):
    graph = Graph()
    for obj in objects:
        node = URIRef(f"http://example.org/ex/{obj.objectIdentifier}")
        sequence_to_graph(obj, node, graph)
        graph.add((DEVICE_IRI, BACNET.contains, node))
    return Application.from_rdflib(graph, DEVICE_IRI)


BUILDERS = pytest.mark.parametrize("build", [_from_json, _from_rdflib])


def _get(app, object_identifier):
    return app.get_object_id(ObjectIdentifier(object_identifier))


@BUILDERS
@pytest.mark.parametrize(
    "obj, expected",
    [
        (_av(), analog.AnalogValueObject),
        (
            _av(priorityArray=_priority_array(), relinquishDefault=Real(50.0)),
            analog.AnalogValueObjectCmd,
        ),
        (
            _av(priorityArray=_priority_array(), **_intrinsic_reporting()),
            analog.AnalogValueObjectIR,
        ),
        (_av(**_fault_detection()), analog.AnalogValueObjectFD),
        (
            AnalogInputObject(
                objectIdentifier="analog-input,1",
                objectName="AI-1",
                presentValue=Real(50.0),
                units="percent",
                **_fault_detection(),
            ),
            analog.AnalogInputObjectFD,
        ),
        (
            BinaryValueObject(
                objectIdentifier="binary-value,1",
                objectName="BV-1",
                presentValue="inactive",
                priorityArray=_priority_array(),
                relinquishDefault="inactive",
            ),
            binary.BinaryValueObjectCmd,
        ),
        (
            _bv(
                priorityArray=_priority_array(),
                relinquishDefault="inactive",
                **_change_of_state(),
            ),
            binary.BinaryValueObjectIR,
        ),
        (
            BinaryInputObject(
                objectIdentifier="binary-input,1",
                objectName="BI-1",
                presentValue="inactive",
                polarity="normal",
                **_change_of_state(),
            ),
            binary.BinaryInputObjectIR,
        ),
    ],
)
async def test_variant(build, obj, expected):
    app = build([_device(), obj])
    try:
        assert type(_get(app, str(obj.objectIdentifier))) is expected
    finally:
        app.close()


@BUILDERS
async def test_commandable(build):
    """The commandable variant uses the priority array."""
    app = build(
        [_device(), _av(priorityArray=_priority_array(), relinquishDefault=Real(50.0))]
    )
    try:
        av = _get(app, "analog-value,1")
        await av.write_property("presentValue", Real(55.0), priority=8)
        assert av.presentValue == 55.0
        assert av.priorityArray[7].real == 55.0

        await av.write_property("presentValue", Null(()), priority=8)
        assert av.presentValue == 50.0
    finally:
        app.close()


@BUILDERS
async def test_intrinsic_reporting_defaults(build):
    """The status properties the event algorithm needs are given the values
    of a newly created object when the configuration does not have them."""
    app = build(
        [_device(), _av(priorityArray=_priority_array(), **_intrinsic_reporting())]
    )
    try:
        av = _get(app, "analog-value,1")
        assert list(av.ackedTransitions) == [1, 1, 1]
        assert list(av.eventEnable) == [1, 1, 1]
        assert len(av.eventTimeStamps) == 3
        assert av.notifyType == NotifyType.alarm
        assert av.eventDetectionEnable
    finally:
        app.close()


@BUILDERS
async def test_binary_value_intrinsic_reporting(build):
    """A commandable Binary Value with an Alarm_Value and a notification
    class is the intrinsic reporting variant, and it goes to OFFNORMAL when
    it takes the alarm value."""
    obj = _bv(
        statusFlags=[0, 0, 0, 0],
        eventState="normal",
        outOfService=False,
        priorityArray=_priority_array(),
        relinquishDefault="inactive",
        **_change_of_state(),
    )
    notification_class = NotificationClassObject(
        objectIdentifier="notification-class,1",
        objectName="NC-1",
        notificationClass=1,
        priority=[10, 20, 30],
        ackRequired=[0, 0, 0],
        recipientList=[],
    )
    app = build([_device(), notification_class, obj])
    try:
        bv = _get(app, "binary-value,1")
        assert type(bv) is binary.BinaryValueObjectIR
        for _ in range(5):
            await asyncio.sleep(0)

        notifications = []

        async def send_notifications(notification_parameters):
            notifications.append(notification_parameters)

        bv._event_algorithm.send_notifications = send_notifications

        await bv.write_property("presentValue", BinaryPV("active"), priority=8)
        for _ in range(5):
            await asyncio.sleep(0)
        assert bv.eventState == EventState.offnormal
        assert len(notifications) == 1
    finally:
        app.close()


@BUILDERS
async def test_no_combined_variant_warns(build, caplog):
    """Intrinsic reporting and fault detection properties match two variants
    and no class has both, the one that matches the most properties is used
    and the missing behavior is a warning."""
    obj = _av(
        priorityArray=_priority_array(), **_intrinsic_reporting(), **_fault_detection()
    )
    with caplog.at_level(logging.WARNING, logger="bacpypes3.app"):
        app = build([_device(), obj])
    try:
        assert type(_get(app, "analog-value,1")) is analog.AnalogValueObjectIR
        assert "AnalogValueObjectFD" in caplog.text
        assert "faultHighLimit, faultLowLimit" in caplog.text
        assert "missing" in caplog.text
    finally:
        app.close()


@BUILDERS
async def test_vendor_class_is_used(build):
    """A class the vendor registered is used as it is."""
    app = build([_device(VARIANT_VENDOR), _av(priorityArray=_priority_array())])
    try:
        assert type(_get(app, "analog-value,1")) is VendorAnalogValueObject
    finally:
        app.close()


def test_select_ignores_application_subclasses():
    """Subclasses of the local classes outside of bacpypes3.local are not
    variants, like the vendor class above."""
    vendor_info = get_vendor_info(999)
    obj = _av()
    graph = sequence_to_graph(obj, DEVICE_IRI)
    predicates = set(graph.predicates(DEVICE_IRI, None))

    def has_property(cls, attr):
        return element_predicate(cls, attr) in predicates

    assert (
        _select_local_object_class(vendor_info, ObjectType.analogValue, has_property)
        is analog.AnalogValueObject
    )
