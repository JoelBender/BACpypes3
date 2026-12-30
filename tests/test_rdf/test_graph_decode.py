"""
Test RDF Decoding
-----------------

Values written by sequence_to_graph() and value_encode() decode back to the
same values, including the AnyAtomic and Any elements whose type is not known
from the element, lists of them, and numbers written by hand.
"""

import pytest
from rdflib import BNode, Graph, Literal, URIRef  # type: ignore[import]
from rdflib.namespace import RDF, XSD  # type: ignore[import]

from bacpypes3.basetypes import (
    BinaryPV,
    DateTime,
    LogRecord,
    LogRecordLogDatum,
    PropertyValue,
    TimeValue,
)
from bacpypes3.constructeddata import Any, AnyAtomic, ArrayOf, ListOf, Sequence
from bacpypes3.object import ScheduleObject
from bacpypes3.primitivedata import (
    BitString,
    ClosingTag,
    ContextTag,
    Date,
    Enumerated,
    Integer,
    Null,
    ObjectIdentifier,
    ObjectType,
    OpeningTag,
    Real,
    TagList,
    Time,
    Unsigned,
)
from bacpypes3.rdf.core import BACNET
from bacpypes3.rdf.util import (
    any_decode,
    anyatomic_decode,
    enumerated_decode,
    extendedlist_to_graph,
    graph_to_element_values,
    graph_to_extendedlist,
    graph_to_sequence,
    integer_decode,
    real_decode,
    sequence_to_graph,
    unsigned_decode,
    value_encode,
)

NODE = URIRef("http://example.org/ex/node")


def _round_trip(seq):
    graph = sequence_to_graph(seq, NODE)
    return graph, graph_to_sequence(graph, NODE, type(seq))


@pytest.mark.parametrize(
    "value",
    [
        Null(()),
        Real(72.0),
        Unsigned(3),
        Integer(-3),
        BinaryPV("active"),
        Enumerated(7),
        BitString([0, 1, 0, 1]),
        Date("2026-11-04"),
        Date((255, 12, 25, 255)),
        Time("08:00:00"),
        Time("08:00:00.50"),
    ],
)
def test_anyatomic_round_trip(value):
    time_value = TimeValue(time=Time("08:00:00"), value=AnyAtomic(value))
    _, result = _round_trip(time_value)

    # AnyAtomic keeps the tags, an enumeration is an Enumerated
    assert result.value.tagList.tagList == time_value.value.tagList.tagList


def test_anyatomic_enumerated_by_name():
    graph = Graph()
    assert anyatomic_decode(graph, BACNET["BinaryPV.active"]) == 1
    assert anyatomic_decode(graph, BACNET["Enumerated.7"]) == 7
    with pytest.raises(ValueError):
        anyatomic_decode(graph, BACNET["NoSuchEnumeration.thing"])


def test_anyatomic_typed_literals():
    graph = Graph()
    assert type(anyatomic_decode(graph, Literal(3, datatype=XSD.unsignedInt))) is (
        Unsigned
    )
    assert type(anyatomic_decode(graph, Literal(-3, datatype=XSD.int))) is Integer
    assert type(anyatomic_decode(graph, Literal("text"))) is not Date
    assert anyatomic_decode(graph, Literal("2026-11-04", datatype=XSD.date)) == Date(
        "2026-11-04"
    )


def test_schedule_present_value_date():
    # the date is xsd:date (YY.1.11) so it comes back as a date
    schedule = ScheduleObject(
        objectIdentifier="schedule,1", presentValue=Date("2026-11-04")
    )
    _, result = _round_trip(schedule)
    assert result.presentValue.get_value() == Date("2026-11-04")


def test_any_atomic_value():
    property_value = PropertyValue(
        propertyIdentifier="present-value", propertyValue=Any(Real(5.0)), priority=8
    )
    _, result = _round_trip(property_value)
    assert (
        result.propertyValue.tagList.tagList
        == property_value.propertyValue.tagList.tagList
    )
    assert result.priority == 8


def test_any_tag_list():
    tag_list = TagList(
        [
            Real(1.0).encode()[0],
            ObjectIdentifier("analog-value,1").encode()[0],
            BinaryPV("active").encode()[0],
            OpeningTag(3),
            ContextTag(0, b"\x05"),
            ClosingTag(3),
        ]
    )
    property_value = PropertyValue(
        propertyIdentifier="present-value", propertyValue=Any(tag_list)
    )
    graph, result = _round_trip(property_value)

    # the value is a blank node with the tags, the element context tags are
    # put back
    assert isinstance(graph.value(NODE, BACNET["property-value"]), BNode)
    assert (
        result.propertyValue.tagList.tagList
        == property_value.propertyValue.tagList.tagList
    )


def test_any_decode_unknown_node():
    graph = Graph()
    with pytest.raises(TypeError):
        any_decode(graph, BNode())


def test_log_record_any_value():
    log_record = LogRecord(
        timestamp=DateTime(date=Date("2026-01-01"), time=Time("00:00:00")),
        logDatum=LogRecordLogDatum(anyValue=Any(Real(1.0))),
    )
    _, result = _round_trip(log_record)
    assert result.timestamp == log_record.timestamp
    assert (
        result.logDatum.anyValue.tagList.tagList
        == log_record.logDatum.anyValue.tagList.tagList
    )


@pytest.mark.parametrize(
    "xlist_class, values",
    [
        (ListOf(AnyAtomic), [AnyAtomic(Real(1.0)), AnyAtomic(Null(()))]),
        (
            ListOf(DateTime),
            [
                DateTime(date=Date("2026-01-01"), time=Time("00:00:00")),
                DateTime(date=Date((255, 12, 25, 255)), time=Time("12:00:00")),
            ],
        ),
    ],
)
def test_list_of(xlist_class, values):
    predicate = BACNET["list"]
    graph = extendedlist_to_graph(xlist_class(values), NODE, predicate)
    result = graph_to_extendedlist(graph, NODE, predicate, xlist_class)
    assert len(result) == len(values)
    for value, result_value in zip(values, result):
        if isinstance(value, AnyAtomic):
            assert result_value.tagList.tagList == value.tagList.tagList
        else:
            assert result_value == value


class SequenceWithArrayOfLists(Sequence):
    _order = ("items",)
    items = ArrayOf(ListOf(Integer), _context=0)


@pytest.mark.parametrize("items", [[[1, 2, 3], [], [4, 5, 6]], [], [[]], [[7]]])
def test_array_of_list_of(items):
    """The elements of a BACnetARRAY of BACnetLIST are RDF lists too."""
    seq = SequenceWithArrayOfLists(items=items)
    _, result = _round_trip(seq)
    assert result == seq
    assert [list(element) for element in result.items] == items
    assert all(isinstance(element, ListOf(Integer)) for element in result.items)


def test_unterminated_list():
    graph = extendedlist_to_graph(ListOf(Integer)([1, 2]), NODE, BACNET["list"])
    last = [s for s, o in graph.subject_objects(RDF.rest) if o == RDF.nil][0]
    graph.remove((last, RDF.rest, RDF.nil))
    with pytest.raises(ValueError, match="unterminated list"):
        graph_to_extendedlist(graph, NODE, BACNET["list"], ListOf(Integer))


def test_unnamed_bits():
    graph = Graph()
    node = value_encode(graph, BitString([0, 0, 1]))
    assert graph.value(node, RDF.first) == Literal(2)
    assert list(anyatomic_decode(graph, node)) == [0, 0, 1]


def test_lenient_numbers():
    graph = Graph()

    # Turtle written by hand, and the Addendum 135-2024ct datatypes
    for literal in (
        Literal(555),
        Literal(555, datatype=XSD.unsignedInt),
        Literal(555, datatype=XSD.nonNegativeInteger),
    ):
        assert unsigned_decode(graph, literal) == 555
    with pytest.raises(ValueError):
        unsigned_decode(graph, Literal(-1))

    assert integer_decode(graph, Literal(-5, datatype=XSD.int)) == -5
    assert real_decode(graph, Literal(72)) == 72.0
    assert real_decode(graph, Literal("72.5", datatype=XSD.decimal)) == 72.5


def test_enumerated_forms():
    graph = Graph()

    # a vendor subclass accepts the IRI of the standard enumeration
    class VendorObjectType(ObjectType):
        vendor_thing = 128

    for value in (
        BACNET["ObjectType.analog-input"],
        BACNET["VendorObjectType.analog-input"],
        Literal(0),
        Literal("analog-input"),
    ):
        assert enumerated_decode(graph, value, VendorObjectType) == 0
    with pytest.raises(ValueError):
        enumerated_decode(graph, BACNET["BinaryPV.active"], VendorObjectType)


def test_element_values():
    schedule = ScheduleObject(
        objectIdentifier="schedule,1",
        presentValue=Real(1.0),
        scheduleDefault=Real(2.0),
    )
    graph = sequence_to_graph(schedule, NODE)
    values = graph_to_element_values(graph, NODE, ScheduleObject)

    # atomic values for AnyAtomic elements, so they can be given to classes
    # that check them, like the local Schedule Object
    assert values["presentValue"] == Real(1.0)
    assert isinstance(values["presentValue"], Real)
    assert values["objectIdentifier"] == ObjectIdentifier("schedule,1")
