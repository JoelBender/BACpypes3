#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Test ArrayOf
------------
"""

import unittest

import pytest

from bacpypes3.constructeddata import Any, ArrayOf, ListOf, Sequence, SequenceOf
from bacpypes3.debugging import ModuleLogger, bacpypes_debugging
from bacpypes3.errors import InvalidTag
from bacpypes3.json.util import json_to_sequence, sequence_to_json
from bacpypes3.primitivedata import (
    ClosingTag,
    Integer,
    OpeningTag,
    Real,
    TagList,
    Unsigned,
)

# some debugging
_debug = 0
_log = ModuleLogger(globals())


@bacpypes_debugging
def array_of_endec(cls, *args, **kwargs):
    """
    Encode an instance of the class using the keyword arguments, then
    decode the tag list using the class and confirm they are identical.
    """
    if _debug:
        array_of_endec._debug("test_endec %r %r %r", cls, args, kwargs)

    obj1 = cls(*args, **kwargs)
    if _debug:
        array_of_endec._debug("    - obj1: %r", obj1)

    tag_list = obj1.encode()
    if _debug:
        array_of_endec._debug("    - tag_list: %r", tag_list)

    obj2 = cls.decode(tag_list)
    if _debug:
        array_of_endec._debug("    - obj2: %r", obj2)

    assert obj1 == obj2


#
#   Thing000
#


Thing000 = ArrayOf(Integer)


@bacpypes_debugging
class TestThing000(unittest.TestCase):
    def test_ctor(self):
        if _debug:
            TestThing000._debug("test_ctor")

        # no ctor parameters
        obj = Thing000()
        assert len(obj) == 0

        # empty array
        obj = Thing000([])
        assert len(obj) == 0

        # single element
        obj = Thing000([1])
        assert len(obj) == 1
        assert isinstance(obj[0], Integer)

    def test_copy(self):
        if _debug:
            TestThing000._debug("test_copy")

        obj1 = Thing000([1, 2, 3])
        obj2 = Thing000(obj1)
        assert obj1 == obj2

    def test_index(self):
        if _debug:
            TestThing000._debug("test_index")

        # no ctor parameters
        obj = Thing000()
        assert len(obj) == 0

    def test_endec_1(self):
        if _debug:
            TestThing000._debug("test_endec_1")

        # encode and decode
        array_of_endec(Thing000, [4, 5])

    def test_extend(self):
        if _debug:
            TestThing000._debug("test_extend")

        # simple array
        obj = Thing000([1, 2, 3])
        assert len(obj) == 3

        # add an item to the end
        obj.append(4)
        assert len(obj) == 4


#
#   Thing001
#


Thing001 = ArrayOf(Integer, _context=1)


@bacpypes_debugging
class TestThing001(unittest.TestCase):
    def test_endec_1(self):
        if _debug:
            TestThing001._debug("test_endec_1")

        # encode and decode
        array_of_endec(Thing001, [4, 5])


#
#   ArrayOf(ListOf(...)) - Clause 20.2.20
#


ListOfInteger = ListOf(Integer)
ArrayOfListOfInteger = ArrayOf(ListOfInteger)
ArrayOfListOfIntegerCtx0 = ArrayOf(ListOfInteger, _context=0)
ArrayOfListOfIntegerCtx1 = ArrayOf(ListOfInteger, _context=1)
FixedArrayOfListOfInteger = ArrayOf(ListOfInteger, _length=3)
ArrayOfListOfUnsigned = ArrayOf(ListOf(Unsigned))


class InnerSequence(Sequence):
    _order = ("a", "b")
    a = SequenceOf(Integer, _context=0)
    b = Integer(_context=1)


ArrayOfListOfInnerSequence = ArrayOf(ListOf(InnerSequence))


class SequenceWithArrayOfLists(Sequence):
    _order = ("items",)
    items: ArrayOfListOfInteger


@bacpypes_debugging
class TestArrayOfListOf(unittest.TestCase):
    def test_ctor_and_copy(self):
        # nested Python lists and tuples
        obj = ArrayOfListOfInteger([[1, 2, 3], [], [4, 5, 6]])
        assert obj == [[1, 2, 3], [], [4, 5, 6]]
        assert all(isinstance(item, ListOfInteger) for item in obj)
        assert all(isinstance(v, Integer) for item in obj for v in item)

        obj_tuple = ArrayOfListOfInteger(((1, 2, 3), (), (4, 5, 6)))
        assert obj_tuple == obj

        # explicit ListOf instances and copy
        explicit = ArrayOfListOfInteger(
            [ListOfInteger([1, 2, 3]), ListOfInteger(), ListOfInteger([4, 5, 6])]
        )
        assert explicit == obj
        assert ArrayOfListOfInteger(obj) == obj
        assert ArrayOfListOfInteger([]) == []

        # foreign types still raise TypeError
        for bad in (
            [1, 2, 3],
            ["123"],
            [ListOf(Real)([1.0])],
            [ListOf(Unsigned)([1])],
            [ArrayOf(Integer)([1])],
        ):
            with pytest.raises(TypeError):
                ArrayOfListOfInteger(bad)

    def test_mutation(self):
        obj = ArrayOfListOfInteger([[1, 2]])
        obj.append([3, 4])
        obj.append([])
        obj.append(ListOfInteger([5]))
        assert obj == [[1, 2], [3, 4], [], [5]]
        assert all(isinstance(item, ListOfInteger) for item in obj)

        # single-index and slice assignment
        obj[1] = [10, 11]
        assert isinstance(obj[1], ListOfInteger)
        assert obj[1] == [10, 11]

        obj[0:2] = [[20], []]
        assert obj == [[20], [], [], [5]]
        assert all(isinstance(item, ListOfInteger) for item in obj)
        assert isinstance(obj[0:2], ArrayOfListOfInteger)

        for bad in (1, "12", ListOf(Unsigned)([1])):
            with pytest.raises(TypeError):
                obj.append(bad)
            with pytest.raises(TypeError):
                obj[0] = bad
            with pytest.raises(TypeError):
                obj[0:1] = [bad]

    def test_fixed_length(self):
        obj = FixedArrayOfListOfInteger()
        assert obj == [[], [], []]
        assert obj[0] is not obj[1]

        obj = FixedArrayOfListOfInteger([[1], [], [2, 3]])
        assert obj == [[1], [], [2, 3]]
        array_of_endec(FixedArrayOfListOfInteger, [[1], [], [2, 3]])
        array_of_endec(FixedArrayOfListOfInteger, [[], [], []])

        obj[1] = [9]
        obj[0:2] = [[4], [5]]
        assert obj == [[4], [5], [2, 3]]

        with pytest.raises(ValueError):
            FixedArrayOfListOfInteger([[1], [2]])
        with pytest.raises(RuntimeError):
            obj.append([6])
        with pytest.raises(ValueError):
            obj[0:2] = [[4]]

    def test_endec_clause_20_2_20(self):
        # exact wire example from ASHRAE 135-2016 Addendum bu (Clause 20.2.20)
        obj = ArrayOfListOfUnsigned([[1, 2, 3], [], [4, 5, 6]])
        tag_list = obj.encode()
        assert tag_list.encode().pduData == bytes.fromhex(
            "0e2101210221030f0e0f0e2104210521060f"
        )
        assert ArrayOfListOfUnsigned.decode(tag_list) == obj

        # round-trips including empty array, empty inner lists, and outer _context
        for cls in (
            ArrayOfListOfInteger,
            ArrayOfListOfIntegerCtx0,
            ArrayOfListOfIntegerCtx1,
        ):
            for value in ([], [[]], [[], []], [[1, 2, 3], [], [4, 5, 6]]):
                array_of_endec(cls, value)

        # constructed inner list elements that themselves use context tag 0
        array_of_endec(
            ArrayOfListOfInnerSequence,
            [[InnerSequence(a=[1, 2], b=3)], [], [InnerSequence(a=[], b=4)]],
        )

    def test_decode_malformed(self):
        # flat values without the [0] frame
        with pytest.raises(InvalidTag):
            ArrayOfListOfInteger.decode(TagList([*Integer(1).encode()]))

        # trailing data behind a good frame
        with pytest.raises(InvalidTag):
            ArrayOfListOfInteger.decode(
                TagList([OpeningTag(0), ClosingTag(0), *Integer(1).encode()])
            )

        # wrong opening tag context
        with pytest.raises(InvalidTag):
            ArrayOfListOfInteger.decode(
                TagList([OpeningTag(1), *Integer(1).encode(), ClosingTag(1)])
            )

        # missing ClosingTag(0)
        with pytest.raises(InvalidTag):
            ArrayOfListOfInteger.decode(TagList([OpeningTag(0), *Integer(1).encode()]))

        # mismatched closing tag
        with pytest.raises(InvalidTag):
            ArrayOfListOfInteger.decode(
                TagList([OpeningTag(0), *Integer(1).encode(), ClosingTag(1)])
            )

        # wrong element type inside the [0] frame
        with pytest.raises(InvalidTag):
            ArrayOfListOfInteger.decode(
                TagList([OpeningTag(0), *Real(1.5).encode(), ClosingTag(0)])
            )

    def test_sequence_assignment_cast(self):
        # Sequence.__setattr__ uses ExtendedList.cast; iterables keep working
        assert SequenceWithArrayOfLists(items=[SequenceOf(Integer)([1])]).items == [[1]]
        assert SequenceWithArrayOfLists(items=[ListOf(Unsigned)([1])]).items == [[1]]
        assert SequenceWithArrayOfLists(items=[range(3)]).items == [[0, 1, 2]]
        assert SequenceWithArrayOfLists(items=[(i for i in [1])]).items == [[1]]

    def test_json_and_rdf_output(self):
        seq = SequenceWithArrayOfLists(items=[[1, 2, 3], [], [4, 5, 6]])
        encoded_json = sequence_to_json(seq)
        assert encoded_json == {"items": [[1, 2, 3], [], [4, 5, 6]]}
        decoded_seq = json_to_sequence(encoded_json, SequenceWithArrayOfLists)
        assert decoded_seq == seq

        rdflib = pytest.importorskip("rdflib")
        from bacpypes3.rdf.util import BACNET, sequence_to_graph

        graph = sequence_to_graph(seq, rdflib.URIRef("urn:test:obj"))
        node = graph.value(rdflib.URIRef("urn:test:obj"), BACNET["items"])
        outer = list(rdflib.collection.Collection(graph, node))
        assert [
            [int(v) for v in rdflib.collection.Collection(graph, inner)]
            for inner in outer
        ] == [[1, 2, 3], [], [4, 5, 6]]


async def test_array_of_list_of_read_write_property_and_any():
    storage = {"val": ArrayOfListOfInteger([[1, 2, 3], [], [4, 5, 6]])}

    def getter():
        return storage["val"]

    def setter(value):
        storage["val"] = value

    whole = await ArrayOfListOfInteger.read_property(getter)
    assert whole == [[1, 2, 3], [], [4, 5, 6]]

    length = await ArrayOfListOfInteger.read_property(getter, index=0)
    assert isinstance(length, Unsigned) and length == 3

    # single element is a plain BACnetLIST without Clause 20.2.20 [0] framing
    elem1 = await ArrayOfListOfInteger.read_property(getter, index=1)
    assert isinstance(elem1, ListOfInteger) and elem1 == [1, 2, 3]
    assert elem1.encode() == ListOfInteger([1, 2, 3]).encode()

    elem2 = await ArrayOfListOfInteger.read_property(getter, index=2)
    assert isinstance(elem2, ListOfInteger) and elem2 == []
    assert len(elem2.encode()) == 0

    # Any(_context=3) round-trip for whole array and for single element
    AnyCtx3 = Any(_context=3)
    any_whole = AnyCtx3(whole)
    assert AnyCtx3.decode(any_whole.encode()).cast_out(ArrayOfListOfInteger) == whole

    any_elem = AnyCtx3(elem1)
    assert AnyCtx3.decode(any_elem.encode()).cast_out(ListOfInteger) == elem1

    any_empty = AnyCtx3(elem2)
    assert AnyCtx3.decode(any_empty.encode()).cast_out(ListOfInteger) == elem2

    await ArrayOfListOfInteger.write_property(getter, setter, [7, 8], index=2)
    assert storage["val"] == [[1, 2, 3], [7, 8], [4, 5, 6]]
    assert isinstance(storage["val"][1], ListOfInteger)
