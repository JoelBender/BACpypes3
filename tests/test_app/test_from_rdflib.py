"""
Test Application.from_rdflib()
------------------------------

The objects of a device are the nodes the bacnet:Device node bacnet:contains
(Addendum 135-2024ct YY.4), one of them is the Device Object with the vendor
identifier.  Like Application.from_json() the class of each object comes
from the vendor information.
"""

import itertools

import pytest

pytest.importorskip("rdflib")

from rdflib import Graph, URIRef  # noqa: E402

from bacpypes3.app import Application  # noqa: E402
from bacpypes3.basetypes import (  # noqa: E402
    BinaryPV,
    EngineeringUnits,
    DailySchedule,
    DateRange,
    PropertyIdentifier,
    TimeValue,
)
from bacpypes3.local.analog import AnalogValueObject  # noqa: E402
from bacpypes3.local.binary import BinaryValueObject  # noqa: E402
from bacpypes3.local.device import DeviceObject  # noqa: E402
from bacpypes3.local.object import _Object  # noqa: E402
from bacpypes3.local.schedule import ScheduleObject  # noqa: E402
from bacpypes3.primitivedata import (  # noqa: E402
    Date,
    Integer,
    ObjectIdentifier,
    ObjectType,
    Real,
    Time,
)
from bacpypes3.rdf import BACnetGraph  # noqa: E402
from bacpypes3.rdf.core import BACNET  # noqa: E402
from bacpypes3.rdf.util import sequence_to_graph  # noqa: E402
from bacpypes3.vendor import VendorInfo  # noqa: E402
from bacpypes3.vlan import VirtualNetwork  # noqa: E402

# a vendor with a proprietary object type
CUSTOM_VENDOR = 9803


class RDFProprietaryObjectType(ObjectType):
    rdf_custom_object = 128


class RDFProprietaryPropertyIdentifier(PropertyIdentifier):
    rdf_custom_property = 512


VendorInfo(CUSTOM_VENDOR, RDFProprietaryObjectType, RDFProprietaryPropertyIdentifier)


class RDFProprietaryObject(_Object):
    _vendor_id = CUSTOM_VENDOR
    objectType: RDFProprietaryObjectType = RDFProprietaryObjectType("rdf_custom_object")
    rdf_custom_property: Integer


# a vendor with its own Device Object class
DEVICE_VENDOR = 9805
VendorInfo(DEVICE_VENDOR)


class RDFVendorDeviceObject(DeviceObject):
    _vendor_id = DEVICE_VENDOR


PREFIXES = """
@prefix bacnet: <http://data.ashrae.org/bacnet/2024#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix ex: <http://example.org/ex/> .
"""

# like the examples in Annex ZZ, an integer is an xsd:integer
DEVICE_TTL = """
ex:dev-15 a bacnet:Device ;
    bacnet:contains ex:dev-15-device .

ex:dev-15-device a bacnet:DeviceObject ;
    bacnet:object-identifier "device,15" ;
    bacnet:object-name "Device-15" ;
    bacnet:vendor-identifier %d ;
    bacnet:max-apdu-length-accepted 1024 ;
    bacnet:segmentation-supported bacnet:Segmentation.no-segmentation .
"""

DEV_15 = URIRef("http://example.org/ex/dev-15")

_network_counter = itertools.count(1)


def _graph(vendor_identifier: int = 999, objects: str = "") -> Graph:
    graph = Graph()
    graph.parse(
        data=PREFIXES + (DEVICE_TTL % vendor_identifier) + objects, format="turtle"
    )
    return graph


def _contains(graph: Graph, node: str) -> None:
    graph.add((DEV_15, BACNET.contains, URIRef("http://example.org/ex/" + node)))


async def test_turtle_objects():
    graph = _graph(
        objects="""
        ex:bv-2 a bacnet:BinaryValueObject ;
            bacnet:object-identifier "binary-value,2" ;
            bacnet:object-name "OCCENAB" ;
            bacnet:description "Occupancy control enabled" ;
            bacnet:present-value bacnet:BinaryPV.active ;
            bacnet:out-of-service false ;
            bacnet:event-state bacnet:EventState.normal .

        ex:av-3 bacnet:object-type bacnet:ObjectType.analog-value ;
            bacnet:object-identifier "analog-value,3" ;
            bacnet:object-name "SETPOINT" ;
            bacnet:present-value 72 ;
            bacnet:units bacnet:EngineeringUnits.degrees-fahrenheit .
        """
    )
    _contains(graph, "bv-2")
    _contains(graph, "av-3")

    app = Application.from_rdflib(graph, DEV_15)
    try:
        assert isinstance(app.device_object, DeviceObject)
        assert app.device_object.objectIdentifier == ObjectIdentifier("device,15")
        assert app.device_object.vendorIdentifier == 999

        bv = app.get_object_name("OCCENAB")
        assert isinstance(bv, BinaryValueObject)
        assert bv.presentValue == BinaryPV.active
        assert not bv.outOfService
        assert bv.description == "Occupancy control enabled"

        av = app.get_object_name("SETPOINT")
        assert isinstance(av, AnalogValueObject)
        assert av.presentValue == 72.0
        assert av.units == EngineeringUnits.degreesFahrenheit
    finally:
        app.close()


async def test_round_trip():
    """Objects written to a graph by the library are the same objects when
    they are read back, including a local Schedule which needs a present
    value when it is created."""
    weekly_schedule = [
        DailySchedule(
            daySchedule=[
                TimeValue(time=Time("08:00:00"), value=Real(72.0)),
                TimeValue(time=Time("17:30:00"), value=Real(65.0)),
            ]
        )
    ] * 7
    objects = [
        DeviceObject(
            objectIdentifier=("device", 1000),
            objectName="Device-1000",
            vendorIdentifier=999,
        ),
        AnalogValueObject(
            objectIdentifier=("analog-value", 1),
            objectName="AV-1",
            presentValue=1.5,
            units="degrees-fahrenheit",
        ),
        ScheduleObject(
            objectIdentifier=("schedule", 1),
            objectName="Schedule-1",
            presentValue=Real(65.0),
            scheduleDefault=Real(65.0),
            effectivePeriod=DateRange(
                startDate=Date("2026-01-01"), endDate=Date("2026-12-31")
            ),
            weeklySchedule=weekly_schedule,
            priorityForWriting=16,
        ),
    ]

    bacnet_graph = BACnetGraph(Graph())
    device_graph = bacnet_graph.create_device(None, objects[0].objectIdentifier)
    for obj in objects:
        proxy = device_graph.create_object(obj.objectIdentifier, type(obj))
        sequence_to_graph(obj, proxy._object_iri, bacnet_graph.graph)

    # a BACnetGraph works as well as the rdflib Graph inside it
    app = Application.from_rdflib(bacnet_graph, device_graph.device_iri)
    try:
        for obj in objects:
            new_obj = app.get_object_id(obj.objectIdentifier)
            assert type(new_obj) is type(obj)
            for attr in ("objectName", "presentValue", "units", "priorityForWriting"):
                assert getattr(new_obj, attr, None) == getattr(obj, attr, None), attr

        schedule = app.get_object_id(ObjectIdentifier("schedule,1"))
        assert schedule.scheduleDefault.get_value() == Real(65.0)
        assert schedule.effectivePeriod.startDate == Date("2026-01-01")
        assert len(schedule.weeklySchedule) == 7
        day = schedule.weeklySchedule[1].daySchedule
        assert [tv.time for tv in day] == [Time("08:00:00"), Time("17:30:00")]
        assert [tv.value.get_value() for tv in day] == [72.0, 65.0]
    finally:
        app.close()


async def test_vendor_device_object():
    """The Device Object class comes from the vendor information like the
    other objects, a class registered by the vendor comes first."""
    graph = _graph(DEVICE_VENDOR)

    app = Application.from_rdflib(graph, DEV_15)
    try:
        assert type(app.device_object) is RDFVendorDeviceObject
        assert app.device_object.vendorIdentifier == DEVICE_VENDOR
        assert app.device_object.objectName == "Device-15"
    finally:
        app.close()

    # without a registered class it is the local Device Object
    app = Application.from_rdflib(_graph(CUSTOM_VENDOR), DEV_15)
    try:
        assert type(app.device_object) is DeviceObject
    finally:
        app.close()


async def test_network_port():
    network_name = f"from-rdflib-{next(_network_counter)}"
    VirtualNetwork(network_name)
    graph = _graph(
        objects=f"""
        ex:port-1 bacnet:object-identifier "network-port,1" ;
            bacnet:object-name "NetworkPort-1" ;
            bacnet:mac-address "01"^^xsd:hexBinary ;
            bacnet:network-interface-name "{network_name}" ;
            bacnet:network-type bacnet:NetworkType.virtual ;
            bacnet:protocol-level bacnet:ProtocolLevel.bacnet-application .
        """
    )
    _contains(graph, "port-1")

    app = Application.from_rdflib(graph, DEV_15)
    try:
        assert app.get_object_name("NetworkPort-1") is not None
        assert len(app.link_layers) == 1
    finally:
        app.close()


@pytest.mark.parametrize(
    "object_type, object_identifier",
    [
        (None, "rdf_custom_object,12"),
        (None, "128,12"),
        ('"rdf_custom_object"', "128,12"),
        ("128", "rdf_custom_object,12"),
        ("bacnet:ObjectType.rdf_custom_object", "128,12"),
    ],
)
async def test_proprietary_object(object_type, object_identifier):
    object_type_ttl = (
        "" if object_type is None else f"bacnet:object-type {object_type};"
    )
    graph = _graph(
        CUSTOM_VENDOR,
        f"""
        ex:custom-12 {object_type_ttl}
            bacnet:object-identifier "{object_identifier}" ;
            bacnet:object-name "Custom-12" ;
            bacnet:rdf_custom_property 3 .
        """,
    )
    _contains(graph, "custom-12")

    app = Application.from_rdflib(graph, DEV_15)
    try:
        obj = app.get_object_name("Custom-12")
        assert isinstance(obj, RDFProprietaryObject)
        object_type, instance = obj.objectIdentifier
        assert (int(object_type), instance) == (128, 12)
        assert obj.rdf_custom_property == 3
    finally:
        app.close()


@pytest.mark.parametrize(
    "objects, message",
    [
        (
            """ex:x bacnet:object-identifier "binary-value,1" ;
                bacnet:object-type bacnet:ObjectType.analog-value .""",
            "mismatched object type",
        ),
        ("""ex:x bacnet:object-identifier "custom-thing,1" .""", "unknown object type"),
        ("""ex:x bacnet:object-name "nameless" .""", "missing object identifier"),
        (
            """ex:x bacnet:object-identifier "device,16" ;
                bacnet:vendor-identifier 999 .""",
            "multiple device objects",
        ),
        (
            """ex:x bacnet:object-identifier "analog-value,1" ;
                bacnet:present-value "warm" .""",
            "http://example.org/ex/x: ",
        ),
    ],
)
def test_object_errors(objects, message):
    graph = _graph(objects=objects)
    _contains(graph, "x")
    with pytest.raises(RuntimeError, match=message):
        Application.from_rdflib(graph, DEV_15)


def test_no_objects():
    with pytest.raises(RuntimeError, match="no objects"):
        Application.from_rdflib(_graph(), URIRef("http://example.org/ex/nothing"))


def test_missing_device_object():
    graph = Graph()
    graph.parse(
        data=PREFIXES
        + """
        ex:dev-15 bacnet:contains ex:av-1 .
        ex:av-1 bacnet:object-identifier "analog-value,1" .
        """,
        format="turtle",
    )
    with pytest.raises(RuntimeError, match="missing device object"):
        Application.from_rdflib(graph, DEV_15)


def test_missing_vendor_identifier():
    graph = Graph()
    graph.parse(
        data=PREFIXES
        + """
        ex:dev-15 bacnet:contains ex:dev .
        ex:dev bacnet:object-identifier "device,15" .
        """,
        format="turtle",
    )
    with pytest.raises(RuntimeError, match="missing vendor identifier"):
        Application.from_rdflib(graph, DEV_15)
