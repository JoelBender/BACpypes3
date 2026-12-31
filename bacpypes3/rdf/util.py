"""
Utility functions
"""

import re
import base64
from functools import partial

from typing import Any, Dict, Optional, Union

from rdflib import Graph, Literal, BNode, URIRef  # type: ignore[import]
from rdflib.namespace import Namespace, RDF, XSD  # type: ignore[import]

from ..debugging import bacpypes_debugging, ModuleLogger

from ..primitivedata import (
    Atomic,
    Null,
    Boolean,
    Unsigned,
    Integer,
    Real,
    Double,
    OctetString,
    CharacterString,
    BitString,
    Enumerated,
    Date,
    DatePattern,
    Time,
    TimePattern,
    ObjectIdentifier,
    Tag,
    TagClass,
)
from ..primitivedata import (
    ClosingTag,
    ContextTag,
    OpeningTag,
    TagList,
    TagNumber,
)
from ..constructeddata import (
    Any as AnyElement,
    AnyAtomic,
    Sequence,  # covers both Sequence and Choice
    ExtendedList,  # covers SequenceOf, ArrayOf, and ListOf
)
from ..basetypes import DateTime, DateTimePattern, WeekNDay

# some debugging
_debug = 0
_log = ModuleLogger(globals())


# note: defined in both core.py and util.py, matches csml2rdf bacnet.ttl
BACNET = Namespace("http://data.ashrae.org/bacnet/2024#")

# enumeration names are analog-value rather that analogValue
_unupper_re = re.compile("[A-Z]{2,}(?:(?=[A-Z][a-z])|$)")
_wordsplit_re = re.compile(r"([a-z0-9])([A-Z])")


def attr_to_predicate(k: str):
    """
    Given an attribute name return its URI.
    """
    # translate DHCPSnork to DhcpSnork, isUTC to isUtc
    k = _unupper_re.sub(lambda m: m.group(0)[0] + m.group(0)[1:].lower(), k)

    # translate lowerCamel to lower-camel
    k = _wordsplit_re.sub(lambda m: m.group(1) + "-" + m.group(2).lower(), k)

    # more exceptions
    k = k.replace("-ipnat-", "-ip-nat-")
    k = k.replace("-ipudp-", "-ip-udp-")

    return BACNET[k]


def element_predicate(seq: Sequence, attr: str):
    """
    Given a sequence and one of its element attribute names, return the URI
    of the predicate, which might be a standard name that cannot be derived
    from the attribute name.
    """
    name = seq._element_names.get(attr)
    if name:
        return BACNET[name]
    return attr_to_predicate(attr)


#
#   Primitive Data
#

_bitstring_as_bits = 0
_bitstring_as_str = 0
_bitstring_as_list = 1

_enumerated_as_str = 0
_enumerated_as_uri = 1
_enumerated_as_datatype = 0

_octetstring_as_base64Binary = 0
_octetstring_as_hexBinary = 1

# dates and times follow Addendum 135-2024ct (YY.1.11 - YY.1.14), a date is
# xsd:date and a time is xsd:time, a date or a time with unspecified fields
# (or a time with hundredths) is a bacnet:datePattern or bacnet:timePattern
# string like "2022-11-* 1" or "15:30:*.*" which keeps the BACnet details
# that xsd:date and xsd:time do not have.  Setting these flags writes every
# date and time in the pattern string form without a datatype (the csml2rdf
# shapes form), the decoders accept both.  Object identifiers are plain
# strings like "analog-input,1" (YY.1.15).
_date_as_string = 0
_time_as_string = 0
_objectidentifier_as_string = 1

# the XSD datatypes accepted when decoding numbers, the encoders write
# xsd:nonNegativeInteger, xsd:integer, xsd:float and xsd:double but Turtle
# written by hand has "555" as an xsd:integer and Addendum 135-2024ct uses
# xsd:unsignedInt and xsd:int
_unsigned_datatypes = (
    XSD.nonNegativeInteger,
    XSD.positiveInteger,
    XSD.unsignedLong,
    XSD.unsignedInt,
    XSD.unsignedShort,
    XSD.unsignedByte,
    XSD.integer,
    XSD.long,
    XSD.int,
    XSD.short,
    XSD.byte,
)
_integer_datatypes = (
    XSD.integer,
    XSD.long,
    XSD.int,
    XSD.short,
    XSD.byte,
    XSD.nonNegativeInteger,
    XSD.positiveInteger,
    XSD.nonPositiveInteger,
    XSD.negativeInteger,
    XSD.unsignedLong,
    XSD.unsignedInt,
    XSD.unsignedShort,
    XSD.unsignedByte,
)
_real_datatypes = (XSD.float, XSD.double, XSD.decimal) + _integer_datatypes

# date and time strings, an unspecified (255) field is "*"
_date_string_re = re.compile(
    r"^([0-9]{4}|[*])-([0-9]{1,2}|[*])-([0-9]{1,2}|[*])(?: ([0-9]|[*]))?$"
)
_time_string_re = re.compile(
    r"^([0-9]{1,2}|[*]):([0-9]{1,2}|[*]):([0-9]{1,2}|[*])(?:[.]([0-9]{1,2}|[*]))?$"
)

# month, week of month and day of week, "12,*,7" is every Sunday in December
_weeknday_string_re = re.compile(r"^([0-9]+|[*]),([0-9]+|[*]),([0-9]+|[*])$")


def _field_encode(value: int, width: int, offset: int = 0) -> str:
    return "*" if value == 255 else "{:0{}d}".format(value + offset, width)


def _field_decode(value: Optional[str], offset: int = 0) -> int:
    return 255 if (value is None) or (value == "*") else int(value) - offset


def _date_string(value) -> str:
    year, month, day, day_of_week = value
    return "{}-{}-{} {}".format(
        _field_encode(year, 4, 1900),
        _field_encode(month, 2),
        _field_encode(day, 2),
        _field_encode(day_of_week, 1),
    )


def _date_from_string(value: str, class_: type = Date) -> DatePattern:
    match = _date_string_re.match(value)
    if not match:
        raise ValueError(f"date string expected: {value!r}")
    year, month, day, day_of_week = match.groups()
    if (day_of_week is None) and ("*" not in (year, month, day)):
        # the day of the week is optional, Date() calculates it
        return class_("{}-{}-{}".format(year, month, day))
    return class_(
        (
            _field_decode(year, 1900),
            _field_decode(month),
            _field_decode(day),
            _field_decode(day_of_week),
        )
    )


def _time_string(value) -> str:
    return ":".join(_field_encode(field, 2) for field in value[:3]) + (
        "." + _field_encode(value[3], 2)
    )


def _time_from_string(value: str, class_: type = Time) -> TimePattern:
    match = _time_string_re.match(value)
    if not match:
        raise ValueError(f"time string expected: {value!r}")
    hour, minute, second, hundredth = match.groups()
    return class_(
        (
            _field_decode(hour),
            _field_decode(minute),
            _field_decode(second),
            0 if hundredth is None else _field_decode(hundredth),
        )
    )


def _datetime_string(value) -> str:
    return _date_string(value.date) + " " + _time_string(value.time)


def _datetime_from_string(value: str, class_: type = DateTime) -> DateTimePattern:
    # the date, an optional day of the week, and the time
    parts = value.split()
    if len(parts) not in (2, 3):
        raise ValueError(f"datetime string expected: {value!r}")
    return class_(
        date=_date_from_string(" ".join(parts[:-1]), class_._elements["date"]),
        time=_time_from_string(parts[-1], class_._elements["time"]),
    )


def null_encode(graph: Graph, value):
    return BACNET.Null


def null_decode(graph: Graph, value):
    assert value == BACNET.Null
    return Null(())


def boolean_encode(graph: Graph, value):
    return Literal(bool(value))


def boolean_decode(graph: Graph, value):
    assert isinstance(value, Literal) and (value.datatype == XSD.boolean)
    return Boolean(value.value)


def unsigned_encode(graph: Graph, value):
    return Literal(value, datatype=XSD.nonNegativeInteger)


def unsigned_decode(graph: Graph, value):
    assert isinstance(value, Literal) and (value.datatype in _unsigned_datatypes)
    if value.value < 0:
        raise ValueError(f"unsigned value expected: {value}")
    return Unsigned(value.value)


def integer_encode(graph: Graph, value):
    return Literal(value, datatype=XSD.integer)


def integer_decode(graph: Graph, value):
    assert isinstance(value, Literal) and (value.datatype in _integer_datatypes)
    return Integer(value.value)


def real_encode(graph: Graph, value):
    return Literal(value, datatype=XSD.float)


def real_decode(graph: Graph, value):
    assert isinstance(value, Literal) and (value.datatype in _real_datatypes)
    return Real(float(value.value))


def double_encode(graph: Graph, value):
    return Literal(value, datatype=XSD.double)


def double_decode(graph: Graph, value):
    assert isinstance(value, Literal) and (value.datatype in _real_datatypes)
    return Double(float(value.value))


def octetstring_encode(graph: Graph, value):
    if _octetstring_as_base64Binary:
        base64_string = base64.b64encode(value).decode()
        return Literal(base64_string, datatype=XSD.base64Binary)

    if _octetstring_as_hexBinary:
        hex_string = value.hex()
        return Literal(hex_string, datatype=XSD.hexBinary)

    raise NotImplementedError("octetstring_encode")


def octetstring_decode(graph: Graph, value):
    if _octetstring_as_base64Binary:
        assert isinstance(value, Literal) and (value.datatype == XSD.base64Binary)
        return OctetString(value.value)

    if _octetstring_as_hexBinary:
        assert isinstance(value, Literal) and (value.datatype == XSD.hexBinary)
        return OctetString(value.value)

    raise NotImplementedError("octetstring_decode")


def characterstring_encode(graph: Graph, value):
    return Literal(value)


def characterstring_decode(graph: Graph, value):
    # a plain literal, with or without a language tag (YY.1.8)
    assert isinstance(value, Literal) and (value.datatype in (None, XSD.string))
    return CharacterString(str(value))


def _rdf_class_name(class_: type) -> str:
    """
    Return the name of an enumeration or bit string class as it is used in
    RDF.  Nested classes use their qualified name like the inline types in
    the CSML (RouterEntry.Status), classes defined in a function fall back
    to the plain class name.
    """
    qualname = class_.__qualname__
    return class_.__name__ if "<" in qualname else qualname


def _member_name(value: URIRef, class_: type) -> str:
    """
    Return the value or bit name from an IRI like bacnet:RouterEntry.Status.busy
    for the class, the class name may contain dots so match it as a prefix.
    """
    prefix = str(BACNET) + _rdf_class_name(class_) + "."
    if not str(value).startswith(prefix):
        raise ValueError(f"{value} is not a value of {_rdf_class_name(class_)}")
    return str(value)[len(prefix) :]


def bitstring_encode(graph: Graph, value):
    """
    Encode a bit string.  The default form (``_bitstring_as_list``) is an RDF
    list of the bits that are set, not the bits themselves: a named bit is a
    URI like ``bacnet:StatusFlags.in-alarm`` and an unnamed bit is an integer
    literal of its position.  No bits set is ``rdf:nil``.
    ``_bitstring_as_bits`` gives a ``bacnet:bitString`` literal of 0's and
    1's like ``"1010"`` and ``_bitstring_as_str`` gives the names joined with
    semicolons like ``"in-alarm;overridden"``.

    The list form does not keep the length of the value, trailing 0's are
    lost.  Decoding pads to the length of the named bits, so this only
    matters for bits past the last named one, such as a plain BitString.
    """
    if _bitstring_as_bits:
        bit_string = "".join(str(bit) for bit in value)
        return Literal(bit_string, datatype=BACNET.bitString)

    if _bitstring_as_str:
        return Literal(str(value))

    if _bitstring_as_list:
        bit_names = {v: k for k, v in value._bitstring_names.items()}

        list_head = list_tail = None
        for bit_number, bit in enumerate(value):
            if not bit:
                continue

            if bit_number in bit_names:
                literal = URIRef(
                    BACNET[
                        _rdf_class_name(value.__class__) + "." + bit_names[bit_number]
                    ]
                )
            else:
                literal = Literal(bit_number)

            # create a blank node referencing the thing
            list_node = BNode()
            graph.add((list_node, RDF.first, literal))
            if not list_head:
                list_head = list_node
            else:
                graph.add((list_tail, RDF.rest, list_node))
            list_tail = list_node

        # end of the list
        if list_head:
            graph.add((list_tail, RDF.rest, RDF.nil))
        else:
            list_head = RDF.nil

        return list_head

    raise NotImplementedError("bitstring_encode")


def bitstring_decode(graph: Graph, value, class_):
    """
    Decode a bit string from the form ``bitstring_encode()`` produces.  In
    the list form every member names a bit that is set, a named bit URI, a
    bit name literal, or an integer position, and these can be mixed.  An
    unknown bit name or a negative position raises ``ValueError``.
    """
    if _bitstring_as_bits:
        assert isinstance(value, Literal) and (value.datatype == BACNET.bitString)
        bit_string = [int(c) for c in str(value) if c in ("0", "1")]
        return class_(bit_string)

    if _bitstring_as_str:
        return class_(str(value))

    if _bitstring_as_list:
        bits_set = set()

        list_node = value
        while list_node != RDF.nil:
            node_value = graph.value(subject=list_node, predicate=RDF.first)

            if isinstance(node_value, Literal) and isinstance(node_value.value, int):
                # an unnamed bit, Literal is a str so check this first
                bit_number = node_value.value
            elif isinstance(node_value, int):
                bit_number = node_value
            elif isinstance(node_value, (URIRef, str)):
                if isinstance(node_value, URIRef):
                    bit_name = _member_name(node_value, class_)
                else:
                    bit_name = str(node_value)
                if bit_name not in class_._bitstring_names:
                    raise ValueError(
                        f"{class_.__name__}: unknown bit name {bit_name!r}"
                    )
                bit_number = class_._bitstring_names[bit_name]
            else:
                raise TypeError(f"named bit: {node_value!r}")

            if bit_number < 0:
                raise ValueError(
                    f"{class_.__name__}: negative bit position {bit_number}"
                )
            bits_set.add(bit_number)

            list_node = graph.value(subject=list_node, predicate=RDF.rest)

        bits_list = []
        if bits_set:
            for bit_number in range(max(max(bits_set) + 1, class_._bitstring_length)):
                bits_list.append(1 if bit_number in bits_set else 0)

        return class_(bits_list)

    raise NotImplementedError("bitstring_decode")


def enumerated_encode(graph: Graph, value):
    if _enumerated_as_str:
        return Literal(value.asn1)
    if _enumerated_as_datatype:
        return Literal(value.asn1, datatype=BACNET[_rdf_class_name(value.__class__)])
    if _enumerated_as_uri:
        return URIRef(BACNET[_rdf_class_name(value.__class__) + "." + value.asn1])

    raise NotImplementedError("enumerated_encode")


def enumerated_decode(graph: Graph, value, class_):
    if _enumerated_as_str:
        assert isinstance(value, Literal)
        return class_(str(value))

    if _enumerated_as_datatype:
        assert isinstance(value, Literal)
        assert value.datatype == BACNET[_rdf_class_name(class_)]
        return class_(str(value))

    if _enumerated_as_uri:
        if isinstance(value, Literal):
            # a number or a name, like Turtle written by hand
            if isinstance(value.value, int) and not isinstance(value.value, bool):
                return class_(value.value)
            return class_(str(value))
        assert isinstance(value, URIRef)

        # the IRI can name the class or one it extends, like
        # bacnet:ObjectType.analog-input for a vendor ObjectType subclass
        member_name = None
        for enum_class in class_.__mro__:
            if not issubclass(enum_class, Enumerated):
                break
            try:
                member_name = _member_name(value, enum_class)
                break
            except ValueError:
                continue
        if member_name is None:
            # raise the error for the class
            member_name = _member_name(value, class_)

        if member_name.isdigit():
            # values without a name, like bacnet:Enumerated.1
            return class_(int(member_name))
        return class_(member_name)

    raise NotImplementedError("enumerated_decode")


def date_encode(graph: Graph, value):
    if not isinstance(value, Date):
        # a date pattern is always typed
        return Literal(_date_string(value), datatype=BACNET.datePattern)
    if _date_as_string:
        return Literal(_date_string(value))
    if value.is_special:
        return Literal(_date_string(value), datatype=BACNET.datePattern)
    else:
        return Literal(value.date)


def date_decode(graph: Graph, value, class_: type = Date):
    """Decode a date or a date pattern from any of the date forms."""
    assert isinstance(value, Literal)
    if value.datatype in (None, XSD.string, BACNET.datePattern):
        try:
            return _date_from_string(str(value), class_)
        except ValueError:
            # the Date string forms, like "2026-11-10 tue"
            return class_(str(value))
    elif value.datatype == XSD.date:
        return class_(value.value)
    else:
        raise TypeError(value.datatype)


def time_encode(graph: Graph, value):
    if not isinstance(value, Time):
        # a time pattern is always typed
        return Literal(_time_string(value), datatype=BACNET.timePattern)
    if _time_as_string:
        return Literal(_time_string(value))
    if value.is_special or value[3]:
        # xsd:time does not have hundredths (YY.1.12)
        return Literal(_time_string(value), datatype=BACNET.timePattern)
    else:
        return Literal(value.time)


def time_decode(graph: Graph, value, class_: type = Time):
    """Decode a time or a time pattern from any of the time forms."""
    assert isinstance(value, Literal)
    if value.datatype in (None, XSD.string, BACNET.timePattern):
        try:
            return _time_from_string(str(value), class_)
        except ValueError:
            return class_(str(value))
    elif value.datatype == XSD.time:
        return class_(value.value)
    else:
        raise TypeError(value.datatype)


def objectidentifier_encode(graph: Graph, value):
    # always the type,instance form, "analog-input,0" or "128,1"
    obj_type, obj_instance = value
    objectidentifier_string = "{},{}".format(obj_type, obj_instance)
    if _objectidentifier_as_string:
        return Literal(objectidentifier_string)
    return Literal(objectidentifier_string, datatype=BACNET.objectIdentifier)


def objectidentifier_decode(graph: Graph, value, class_: type = ObjectIdentifier):
    """Decode an object identifier, the class can be the vendor specific
    version that knows the names of proprietary object types."""
    assert isinstance(value, Literal) and (
        value.datatype in (None, XSD.string, BACNET.objectIdentifier)
    )
    return class_(str(value))


def datetime_encode(graph: Graph, value):
    if not isinstance(value, DateTime):
        # a datetime pattern is always typed
        return Literal(_datetime_string(value), datatype=BACNET.dateTimePattern)
    if value.is_special:
        return Literal(_datetime_string(value), datatype=BACNET.dateTimePattern)
    else:
        return Literal(value.datetime)


def datetime_decode(graph: Graph, value, class_: type = DateTime):
    """Decode a datetime or a datetime pattern from any of the forms."""
    assert isinstance(value, Literal)
    if value.datatype in (None, XSD.string, BACNET.dateTimePattern):
        try:
            return _datetime_from_string(str(value), class_)
        except ValueError:
            # the DateTime string forms, like "2026-11-10 tue 12:00:00.00"
            return class_(str(value))
    elif value.datatype == XSD.dateTime:
        return class_(value.value)
    else:
        raise TypeError(value.datatype)


def weeknday_encode(graph: Graph, value):
    return Literal(
        ",".join(_field_encode(field, 1) for field in value),
        datatype=BACNET.weekNDay,
    )


def weeknday_decode(graph: Graph, value, class_: type = WeekNDay):
    """Decode a BACnetWeekNDay from the string form or the octet string."""
    assert isinstance(value, Literal)
    if value.datatype in (None, XSD.string, BACNET.weekNDay):
        match = _weeknday_string_re.match(str(value))
        if not match:
            raise ValueError(f"weeknday string expected: {str(value)!r}")
        return class_(bytes(_field_decode(field) for field in match.groups()))
    elif value.datatype in (XSD.hexBinary, XSD.base64Binary):
        return class_(value.value)
    else:
        raise TypeError(value.datatype)


#
#
#


def atomic_encode(graph: Graph, value) -> Literal:
    if isinstance(value, Null):
        literal = null_encode(graph, value)
    elif isinstance(value, Boolean):
        literal = boolean_encode(graph, value)
    elif isinstance(value, Unsigned):
        literal = unsigned_encode(graph, value)
    elif isinstance(value, Integer):
        literal = integer_encode(graph, value)
    elif isinstance(value, Real):
        literal = real_encode(graph, value)
    elif isinstance(value, Double):
        literal = double_encode(graph, value)
    elif isinstance(value, WeekNDay):
        # WeekNDay is an OctetString, check it first
        literal = weeknday_encode(graph, value)
    elif isinstance(value, OctetString):
        literal = octetstring_encode(graph, value)
    elif isinstance(value, CharacterString):
        literal = characterstring_encode(graph, value)
    elif isinstance(value, BitString):
        literal = bitstring_encode(graph, value)
    elif isinstance(value, Enumerated):
        literal = enumerated_encode(graph, value)
    elif isinstance(value, DatePattern):
        literal = date_encode(graph, value)
    elif isinstance(value, TimePattern):
        literal = time_encode(graph, value)
    elif isinstance(value, ObjectIdentifier):
        literal = objectidentifier_encode(graph, value)
    elif isinstance(value, DateTimePattern):
        literal = datetime_encode(graph, value)
    else:
        raise TypeError("atomic element expected: " + str(type(value)))

    return literal


def atomic_decode(graph: Graph, literal, class_) -> Atomic:
    if issubclass(class_, Null):
        value = null_decode(graph, literal)
    elif issubclass(class_, Boolean):
        value = boolean_decode(graph, literal)
    elif issubclass(class_, Unsigned):
        value = unsigned_decode(graph, literal)
    elif issubclass(class_, Integer):
        value = integer_decode(graph, literal)
    elif issubclass(class_, Real):
        value = real_decode(graph, literal)
    elif issubclass(class_, Double):
        value = double_decode(graph, literal)
    elif issubclass(class_, WeekNDay):
        value = weeknday_decode(graph, literal, class_)
    elif issubclass(class_, OctetString):
        value = octetstring_decode(graph, literal)
    elif issubclass(class_, CharacterString):
        value = characterstring_decode(graph, literal)
    elif issubclass(class_, BitString):
        value = bitstring_decode(graph, literal, class_)
    elif issubclass(class_, Enumerated):
        value = enumerated_decode(graph, literal, class_)
    elif issubclass(class_, DatePattern):
        value = date_decode(graph, literal, class_)
    elif issubclass(class_, TimePattern):
        value = time_decode(graph, literal, class_)
    elif issubclass(class_, ObjectIdentifier):
        value = objectidentifier_decode(graph, literal, class_)
    elif issubclass(class_, DateTimePattern):
        value = datetime_decode(graph, literal, class_)
    else:
        raise TypeError("not an atomic element")

    return value


#
#   Any
#


def any_encode(graph: Graph, value: AnyElement) -> Union[Literal, URIRef, BNode]:
    """Encode an Any or AnyAtomic.  When the content is a single application
    tagged value it is encoded like any other value of that type, so a
    schedule-default of 72.0 is the same literal as a present-value of
    72.0.  Anything else (context tagged or
    constructed content whose type is not known without the property
    context) becomes a blank node whose bacnet:any is an RDF list with one
    node per tag, following Any.dict_contents() (the analysis module JSON):

        [ bacnet:any ( [ bacnet:real "1.0"^^xsd:float ] [ bacnet:open 3 ]
                       [ bacnet:context 0 ; bacnet:data "05"^^xsd:hexBinary ]
                       [ bacnet:close 3 ] ) ]

    Context tags keep their data (hex) because its type is not known."""
    if value.tagList is None:
        return BACNET.Null

    if isinstance(value, AnyAtomic):
        try:
            return value_encode(graph, value.get_value())
        except TypeError:
            pass

    # an Any inside a sequence carries its context tag, look inside it
    tags = list(value.tagList)
    if (
        (len(tags) >= 2)
        and (tags[0].tag_class == TagClass.opening)
        and (tags[-1].tag_class == TagClass.closing)
        and (tags[0].tag_number == tags[-1].tag_number)
    ):
        tags = tags[1:-1]
    if (len(tags) == 1) and (tags[0].tag_class == TagClass.application):
        return atomic_encode(graph, tags[0].app_to_object())

    node = BNode()
    head = RDF.nil
    for tag in reversed(tags):
        list_node = BNode()
        graph.add((list_node, RDF.first, tag_encode(graph, tag)))
        graph.add((list_node, RDF.rest, head))
        head = list_node
    graph.add((node, BACNET["any"], head))
    return node


def tag_encode(graph: Graph, tag: Tag) -> BNode:
    """Encode one tag of an Any the way Tag.dict_contents() describes it."""
    node = BNode()
    if tag.tag_class == TagClass.application:
        graph.add(
            (
                node,
                attr_to_predicate(Tag._app_tag_name[tag.tag_number]),
                atomic_encode(graph, tag.app_to_object()),
            )
        )
    elif tag.tag_class == TagClass.opening:
        graph.add((node, BACNET["open"], Literal(tag.tag_number)))
    elif tag.tag_class == TagClass.closing:
        graph.add((node, BACNET["close"], Literal(tag.tag_number)))
    elif tag.tag_class == TagClass.context:
        graph.add((node, BACNET["context"], Literal(tag.tag_number)))
        graph.add(
            (
                node,
                BACNET["data"],
                Literal(bytes(tag.tag_data).hex(), datatype=XSD.hexBinary),
            )
        )
    else:
        raise TypeError(f"unexpected tag class: {tag.tag_class}")
    return node


def value_encode(graph: Graph, value: Any) -> Union[Literal, URIRef, BNode]:
    """Encode any BACnet value and return the node that represents it, adding
    triples to the graph for blank nodes and lists as needed."""
    if isinstance(value, Atomic):
        return atomic_encode(graph, value)
    if isinstance(value, DateTimePattern):
        # DateTime is a Sequence, check it first
        return datetime_encode(graph, value)
    if isinstance(value, Sequence):
        node = BNode()
        sequence_to_graph(value, node, graph)
        return node
    if isinstance(value, ExtendedList):
        return extendedlist_to_node(value, graph)
    if isinstance(value, AnyElement):
        # covers AnyAtomic
        return any_encode(graph, value)

    raise TypeError(f"unable to encode {type(value).__name__}")


#
#   Constructed Data
#


@bacpypes_debugging
def sequence_to_graph(
    seq: Sequence, node: URIRef, graph: Optional[Graph] = None
) -> Graph:
    """Encode a sequence as a graph."""
    if _debug:
        sequence_to_graph._debug("sequence_to_graph %r %r %r", seq, node, graph)

    # make a graph if one wasn't provided
    if graph is None:
        graph = Graph()
        graph.bind("bacnet", BACNET)

    for attr, element in seq._elements.items():
        # ask the element to get the value
        getattr_fn = partial(seq.__getattribute__, attr)
        value = element.get_attribute(getter=getattr_fn)
        if _debug:
            sequence_to_graph._debug(f"    - {attr}, {element}: {value}")
        if value is None:
            continue

        graph.add((node, element_predicate(seq, attr), value_encode(graph, value)))

    return graph


def _enumerated_classes(class_: type = Enumerated):
    """Generate the enumeration classes derived from a class."""
    for subclass in class_.__subclasses__():
        yield subclass
        yield from _enumerated_classes(subclass)


def _enumerated_from_uri(value: URIRef) -> Enumerated:
    """Decode an enumerated value from an IRI without knowing its class, like
    bacnet:Enumerated.1 or bacnet:BinaryPV.active, the value of an AnyAtomic
    or Any element."""
    if not str(value).startswith(str(BACNET)):
        raise ValueError(f"enumerated value expected: {value}")
    class_name, _, member_name = str(value)[len(str(BACNET)) :].rpartition(".")
    if not class_name:
        raise ValueError(f"enumerated value expected: {value}")

    if member_name.isdigit():
        return Enumerated(int(member_name))
    for enum_class in _enumerated_classes():
        if _rdf_class_name(enum_class) == class_name:
            return enum_class(member_name)

    raise ValueError(f"unknown enumeration: {value}")


def anyatomic_decode(graph: Graph, value) -> Atomic:
    """Decode the value of an AnyAtomic element, the class of the value is
    not known so it comes from the node, an IRI is a null or an enumerated
    value, a blank node is a bit string, and literals are decoded by their
    datatype.  A plain literal is a character string, an object identifier
    is also a plain literal (YY.1.15) so it cannot be distinguished.  The
    atomic value is returned, the element casts it to an AnyAtomic."""
    if value == BACNET.Null:
        return Null(())
    if isinstance(value, BNode) or (value == RDF.nil):
        return bitstring_decode(graph, value, BitString)
    if isinstance(value, URIRef):
        return _enumerated_from_uri(value)
    if not isinstance(value, Literal):
        raise ValueError(f"atomic value expected: {value!r}")

    datatype = value.datatype
    if datatype == XSD.boolean:
        return boolean_decode(graph, value)
    if datatype in (
        XSD.nonNegativeInteger,
        XSD.positiveInteger,
        XSD.unsignedLong,
        XSD.unsignedInt,
        XSD.unsignedShort,
        XSD.unsignedByte,
    ):
        return unsigned_decode(graph, value)
    if datatype in _integer_datatypes:
        return integer_decode(graph, value)
    if datatype in (XSD.float, XSD.decimal):
        return real_decode(graph, value)
    if datatype == XSD.double:
        return double_decode(graph, value)
    if datatype in (XSD.base64Binary, XSD.hexBinary):
        return OctetString(value.value)
    if datatype in (None, XSD.string):
        return characterstring_decode(graph, value)
    if datatype == BACNET.bitString:
        assert _bitstring_as_bits
        return bitstring_decode(graph, value, BitString)
    if datatype in (BACNET.datePattern, XSD.date):
        return date_decode(graph, value)
    if datatype in (BACNET.timePattern, XSD.time):
        return time_decode(graph, value)
    if datatype == BACNET.weekNDay:
        return weeknday_decode(graph, value)
    if datatype == BACNET.objectIdentifier:
        return objectidentifier_decode(graph, value)

    raise ValueError(f"unknown datatype: {datatype}")


def tag_decode(graph: Graph, node) -> Tag:
    """Decode one tag of an Any, the inverse of tag_encode()."""
    tag_number = graph.value(node, BACNET["open"])
    if tag_number is not None:
        return OpeningTag(int(tag_number))
    tag_number = graph.value(node, BACNET["close"])
    if tag_number is not None:
        return ClosingTag(int(tag_number))
    tag_number = graph.value(node, BACNET["context"])
    if tag_number is not None:
        data = graph.value(node, BACNET["data"])
        return ContextTag(int(tag_number), b"" if data is None else bytes(data.value))

    for app_tag_number, app_tag_name in enumerate(Tag._app_tag_name):
        if app_tag_name.startswith("reserved"):
            continue
        value = graph.value(node, attr_to_predicate(app_tag_name))
        if value is None:
            continue

        tag_class = Tag._app_tag_class[app_tag_number]
        if app_tag_number == TagNumber.enumerated:
            atomic_value = (
                _enumerated_from_uri(value)
                if isinstance(value, URIRef)
                else Enumerated(int(value))
            )
        else:
            atomic_value = atomic_decode(graph, value, tag_class)
        (tag,) = atomic_value.encode()
        return tag

    raise ValueError(f"tag expected: {node}")


def any_decode(
    graph: Graph, value, class_: type = AnyElement
) -> Union[Atomic, TagList]:
    """Decode the value of an Any element, the inverse of any_encode().  A
    single value is decoded like the value of an AnyAtomic element and the
    element encodes it, a blank node with a bacnet:any list is decoded tag
    by tag and returned as a tag list, wrapped in the context tags of the
    element like Any.cast() does."""
    if not isinstance(value, BNode):
        return anyatomic_decode(graph, value)

    tag_list_node = graph.value(value, BACNET["any"])
    if tag_list_node is None:
        if graph.value(value, RDF.first) is not None:
            # a bit string as an RDF list
            return anyatomic_decode(graph, value)
        raise TypeError(f"unable to decode {value} as an Any value")

    tags = []
    list_node = tag_list_node
    while list_node != RDF.nil:
        tags.append(tag_decode(graph, graph.value(list_node, RDF.first)))
        list_node = graph.value(list_node, RDF.rest)
        if list_node is None:
            raise ValueError(f"unterminated list: {tag_list_node}")

    context = getattr(class_, "_context", None)
    if context is not None:
        tags = [OpeningTag(context)] + tags + [ClosingTag(context)]
    return TagList(tags)


def value_decode(graph: Graph, value, class_: type) -> Any:
    """Decode the node of a value, the inverse of value_encode().  An extended
    list is the head of an RDF list, like the elements of a BACnetARRAY of
    BACnetLIST."""
    if issubclass(class_, Atomic):
        return atomic_decode(graph, value, class_)
    if issubclass(class_, DateTimePattern):
        # DateTime is a Sequence encoded as a literal, check it first
        return datetime_decode(graph, value, class_)
    if issubclass(class_, Sequence):
        return graph_to_sequence(graph, value, class_)
    if issubclass(class_, ExtendedList):
        return node_to_extendedlist(graph, value, class_)
    if issubclass(class_, AnyAtomic):
        # AnyAtomic is an Any, check it first
        return anyatomic_decode(graph, value)
    if issubclass(class_, AnyElement):
        return any_decode(graph, value, class_)

    raise TypeError(f"unable to decode {class_}")


@bacpypes_debugging
def graph_to_element_values(graph: Graph, node, seq_class: type) -> Dict[str, Any]:
    """Decode the element values of a sequence from a graph and return them
    as a dictionary of attribute names and values, suitable for passing to
    the class as keyword arguments.  This is useful for objects that need
    values when they are created, like a local Schedule Object."""
    if _debug:
        graph_to_element_values._debug(
            "graph_to_element_values %r %r %r", graph, node, seq_class
        )

    values: Dict[str, Any] = {}
    for attr, element in seq_class._elements.items():
        predicate = element_predicate(seq_class, attr)
        literal = graph.value(subject=node, predicate=predicate)
        if _debug:
            graph_to_element_values._debug(
                "    - attr, element, literal: %r, %r, %r", attr, element, literal
            )
        if literal is None:
            continue

        if issubclass(element, ExtendedList):
            value = graph_to_extendedlist(graph, node, predicate, element)
        else:
            value = value_decode(graph, literal, element)

        values[attr] = value

    return values


@bacpypes_debugging
def graph_to_sequence(graph: Graph, node: URIRef, seq_class: type) -> Sequence:
    """Decode a sequence from a graph."""
    if _debug:
        graph_to_sequence._debug("graph_to_sequence %r %r %r", graph, node, seq_class)

    values = graph_to_element_values(graph, node, seq_class)

    # create an instance of the class
    seq = seq_class()

    for attr, value in values.items():
        element = seq._elements[attr]

        # ask the element to set the value
        getattr_fn = partial(seq.__getattribute__, attr)
        setattr_fn = partial(seq.__setattr__, attr)
        element.set_attribute(
            getter=getattr_fn,
            setter=setattr_fn,
            value=value,
        )

    # return the sequence
    return seq


#
#   ExtendedList
#


@bacpypes_debugging
def extendedlist_to_graph(
    xlist: ExtendedList,
    subject: URIRef,
    predicate: URIRef,
    graph: Optional[Graph] = None,
) -> Graph:
    """Encode an extended list as a graph."""
    if _debug:
        extendedlist_to_graph._debug(
            "extendedlist_to_graph %r %r %r %r", xlist, subject, predicate, graph
        )

    # make a graph if one wasn't provided
    if graph is None:
        graph = Graph()
        graph.bind("bacnet", BACNET)

    for value in xlist:
        # create a blank node referencing the thing
        list_node = BNode()
        graph.add((list_node, RDF.first, value_encode(graph, value)))

        # chain along this list node
        graph.add((subject, predicate, list_node))
        subject = list_node
        predicate = RDF.rest

    # end of the list
    graph.add((subject, predicate, RDF.nil))

    return graph


def extendedlist_to_node(xlist: ExtendedList, graph: Graph) -> Union[URIRef, BNode]:
    """Encode an extended list as an RDF list and return its head, which is
    rdf:nil for an empty list."""
    head = BNode()
    extendedlist_to_graph(xlist, head, RDF.rest, graph)
    first = graph.value(head, RDF.rest)
    graph.remove((head, RDF.rest, first))
    return first


@bacpypes_debugging
def graph_to_extendedlist(
    graph: Graph, subject: URIRef, predicate: URIRef, xlist_class: type
) -> ExtendedList:
    """Decode an extended list from a graph."""
    if _debug:
        graph_to_extendedlist._debug(
            "graph_to_extendedlist %r %r %r %r", graph, subject, predicate, xlist_class
        )

    list_node = graph.value(subject=subject, predicate=predicate)
    if _debug:
        graph_to_extendedlist._debug("    - list_node: %r", list_node)
    if list_node is None:
        return None

    return node_to_extendedlist(
        graph, list_node, xlist_class, where=f"{subject} {predicate}"
    )


def node_to_extendedlist(
    graph: Graph, list_node, xlist_class: type, where: str = ""
) -> ExtendedList:
    """Decode an extended list from the head of an RDF list, the inverse of
    extendedlist_to_node().  The error for a list that doesn't end with
    rdf:nil says where it is."""
    head = list_node
    xlist = []
    xlist_class_subtype = xlist_class._subtype  # type: ignore[attr-defined]

    while list_node != RDF.nil:
        node_value = graph.value(subject=list_node, predicate=RDF.first)
        xlist.append(value_decode(graph, node_value, xlist_class_subtype))

        list_node = graph.value(subject=list_node, predicate=RDF.rest)
        if list_node is None:
            raise ValueError(f"unterminated list: {where or head}")

    return xlist_class(xlist)
