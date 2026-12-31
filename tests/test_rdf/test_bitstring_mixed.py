#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Test RDF Bit Strings With Named and Unnamed Bits
------------------------------------------------

The default RDF form of a bit string is a list of the bits that are set, a
named bit is a URI and an unnamed bit is an integer literal of its position.
"""

import pytest
from rdflib import BNode, Graph, Literal  # type: ignore[import]
from rdflib.collection import Collection  # type: ignore[import]

from bacpypes3.basetypes import StatusFlags
from bacpypes3.rdf.util import BACNET, atomic_decode, atomic_encode


def status_flags_list(graph, *members):
    """Build an RDF list of bit string members and return its head."""
    head = BNode()
    Collection(graph, head, list(members))
    return head


@pytest.mark.parametrize(
    "members, bits",
    [
        ((BACNET["StatusFlags.in-alarm"], Literal(2)), [1, 0, 1, 0]),
        ((BACNET["StatusFlags.in-alarm"], Literal(1)), [1, 1, 0, 0]),
        ((Literal(0), Literal(1)), [1, 1, 0, 0]),
        ((Literal(1),), [0, 1, 0, 0]),
        ((BACNET["StatusFlags.in-alarm"], Literal(5)), [1, 0, 0, 0, 0, 1]),
    ],
)
def test_bitstring_mixed_decode(members, bits):
    graph = Graph()
    head = status_flags_list(graph, *members)

    assert list(atomic_decode(graph, head, StatusFlags)) == bits


@pytest.mark.parametrize(
    "value, members",
    [
        (
            StatusFlags([1, 0, 1, 0]),
            [BACNET["StatusFlags.in-alarm"], BACNET["StatusFlags.overridden"]],
        ),
        (StatusFlags([0, 1]), [BACNET["StatusFlags.fault"]]),
        (StatusFlags(["in-alarm", 5]), [BACNET["StatusFlags.in-alarm"], Literal(5)]),
    ],
)
def test_bitstring_mixed_round_trip(value, members):
    graph = Graph()
    head = atomic_encode(graph, value)

    assert list(graph.items(head)) == members
    assert atomic_decode(graph, head, StatusFlags) == value


@pytest.mark.parametrize(
    "members, message",
    [
        ((BACNET["StatusFlags.bogus"],), "StatusFlags: unknown bit name 'bogus'"),
        (
            (BACNET["StatusFlags.in-alarm"], Literal("bogus")),
            "StatusFlags: unknown bit name 'bogus'",
        ),
        ((Literal(-1), Literal(2)), "StatusFlags: negative bit position -1"),
        (
            (BACNET["Reliability.overrange"],),
            "is not a value of StatusFlags",
        ),
    ],
)
def test_bitstring_bad_bit(members, message):
    graph = Graph()
    head = status_flags_list(graph, *members)

    with pytest.raises(ValueError, match=message):
        atomic_decode(graph, head, StatusFlags)
