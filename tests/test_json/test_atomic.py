"""Tests for JSON encoding and decoding of BACnet atomic values."""

import json

from copy import deepcopy

import pytest

from bacpypes3.basetypes import BinaryPV, LogRecord, LogRecordLogDatum
from bacpypes3.json.util import (
    atomic_decode,
    atomic_encode,
    json_to_sequence,
)
from bacpypes3.primitivedata import (
    BitString,
    Boolean,
    CharacterString,
    Date,
    Double,
    Enumerated,
    Integer,
    Null,
    ObjectIdentifier,
    OctetString,
    Real,
    Time,
    Unsigned,
)


class SampleBitString(BitString):
    first = 0
    second = 1


class QuickBrownFox(Enumerated):
    quick = 0
    brown = 1
    fox = 2


class EmptyEnumerated(Enumerated):
    pass


class SharedNameOne(Enumerated):
    shared = 4


class SharedNameTwo(Enumerated):
    shared = 5


@pytest.mark.parametrize(
    "value, expected_json",
    [
        (Null(()), []),
        (Boolean(False), False),
        (Boolean(True), True),
        (Unsigned(7), 7),
        (Unsigned(0xFFFFFFFF), 0xFFFFFFFF),
        (Integer(0), 0),
        (Integer(-7), -7),
        (Integer(9), 9),
        (Real(1.25), 1.25),
        (Double(-2.5), -2.5),
        (OctetString(b"\x00\xff"), "00ff"),
        (CharacterString("BACnet"), "BACnet"),
        (CharacterString("café"), "café"),
        (BitString([1]), [0]),
        (BitString([0, 1]), [1]),
        (BitString([1, 1]), [0, 1]),
        (SampleBitString([0, 2]), ["first", 2]),
        (Enumerated(0), "0"),
        (Enumerated(1), "1"),
        (Enumerated(123), "123"),
        (QuickBrownFox("brown"), "brown"),
        (BinaryPV("inactive"), "inactive"),
        (BinaryPV("active"), "active"),
        (Enumerated(BinaryPV("inactive")), "inactive"),
        (Date("2026-09-25"), "2026-09-25"),
        (Date("1901-*-*"), "1901-*-* *"),
        (Time("16:58:24.39"), "16:58:24.39"),
        (Time("01:02:*"), "01:02:*.*"),
        (ObjectIdentifier("analog-input,1"), "analog-input,1"),
    ],
    ids=lambda value: type(value).__name__,
)
def test_atomic_json_roundtrip(value, expected_json):
    literal = atomic_encode(value)

    assert literal == expected_json

    decoded = atomic_decode(literal, type(value))

    assert decoded == value
    assert type(decoded) is type(value)


@pytest.mark.parametrize("cls", [Real, Double])
@pytest.mark.parametrize("json_text, value", [("72", 72.0), ("-1", -1.0), ("0", 0.0)])
def test_real_without_decimal_point(cls, json_text, value):
    """JavaScript writes 72.0 as 72, and it is natural in a configuration."""
    decoded = atomic_decode(json.loads(json_text), cls)
    assert isinstance(decoded, cls)
    assert decoded == value
    assert (
        decoded.encode().tagList[0].tag_data == cls(value).encode().tagList[0].tag_data
    )


@pytest.mark.parametrize("value", [True, "72", None])
def test_real_not_a_number(value):
    with pytest.raises(AssertionError):
        atomic_decode(value, Real)


def test_generic_enumerated_reconstructs_unique_symbolic_value():
    record = {
        "timestamp": {
            "date": "2026-09-25",
            "time": "16:58:24.39",
        },
        "log-datum": {
            "enumerated-value": "inactive",
        },
        "status-flags": [],
    }

    decoded = json_to_sequence(deepcopy(record), LogRecord)

    assert isinstance(decoded.logDatum, LogRecordLogDatum)
    assert isinstance(decoded.logDatum.enumeratedValue, Enumerated)
    assert decoded.logDatum.enumeratedValue == BinaryPV.inactive


def test_empty_enumerated_subclass_does_not_use_generic_symbol_lookup():
    with pytest.raises(ValueError, match="inactive"):
        atomic_decode("inactive", EmptyEnumerated)


@pytest.mark.parametrize("value", ["active", "shared"])
def test_generic_enumerated_rejects_ambiguous_symbolic_value(value):
    with pytest.raises(ValueError, match="ambiguous"):
        atomic_decode(value, Enumerated)


class SampleStatusFlags(BitString):
    inAlarm = 0
    fault = 1
    overridden = 2
    outOfService = 3


@pytest.mark.parametrize(
    "literal, bits, expected_json",
    [
        (["in-alarm", 2], [1, 0, 1, 0], ["in-alarm", "overridden"]),
        (["in-alarm", 1], [1, 1, 0, 0], ["in-alarm", "fault"]),
        (["in-alarm", 0], [1, 0, 0, 0], ["in-alarm"]),
        (["fault", 0, 1], [1, 1, 0, 0], ["in-alarm", "fault"]),
        (["in-alarm", "2"], [1, 0, 1, 0], ["in-alarm", "overridden"]),
        (["in-alarm", 5], [1, 0, 0, 0, 0, 1], ["in-alarm", 5]),
        ([5, "out-of-service"], [0, 0, 0, 1, 0, 1], ["out-of-service", 5]),
    ],
)
def test_bitstring_mixed_named_and_unnamed_bits(literal, bits, expected_json):
    decoded = atomic_decode(literal, SampleStatusFlags)

    assert type(decoded) is SampleStatusFlags
    assert list(decoded) == bits
    assert atomic_encode(decoded) == expected_json


def test_bitstring_unknown_bit_name():
    with pytest.raises(ValueError, match="unknown bit name 'bogus'"):
        atomic_decode(["in-alarm", "bogus"], SampleStatusFlags)
