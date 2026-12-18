#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Test RDF AnyAtomic Bit String Decoding
--------------------------------------

With bit strings written as bit literals, an AnyAtomic element holding a
bit string is encoded as a bacnet:bitString literal and must decode again.
"""

import pytest
from rdflib import Graph, URIRef  # type: ignore[import]

from bacpypes3.basetypes import TimeValue
from bacpypes3.primitivedata import BitString, Time
from bacpypes3.rdf import util


@pytest.fixture
def bitstring_as_bits(monkeypatch):
    monkeypatch.setattr(util, "_bitstring_as_bits", 1)
    monkeypatch.setattr(util, "_bitstring_as_str", 0)
    monkeypatch.setattr(util, "_bitstring_as_list", 0)


def test_any_atomic_bitstring_round_trip(bitstring_as_bits):
    node = URIRef("urn:time-value")
    graph = util.sequence_to_graph(
        TimeValue(time=Time("12:00:00"), value=BitString([1, 0, 1])), node, Graph()
    )

    time_value = util.graph_to_sequence(graph, node, TimeValue)

    assert list(time_value.value.get_value()) == [1, 0, 1]
