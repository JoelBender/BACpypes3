"""Tests for JSON encoding and decoding of BACnet constructed data."""

from copy import deepcopy

import pytest

from bacpypes3.basetypes import BinaryPV, DateTime, LogRecord, LogRecordLogDatum
from bacpypes3.json.util import json_to_sequence, sequence_to_json
from bacpypes3.primitivedata import Boolean, Date, Null, Real, Time, Unsigned


@pytest.mark.parametrize(
    "log_datum",
    [
        LogRecordLogDatum(enumeratedValue=BinaryPV("inactive")),
        LogRecordLogDatum(realValue=Real(21.5)),
        LogRecordLogDatum(unsignedValue=Unsigned(42)),
        LogRecordLogDatum(booleanValue=Boolean(True)),
        LogRecordLogDatum(nullValue=Null(())),
    ],
    ids=["enumerated-inactive", "real", "unsigned", "boolean", "null"],
)
def test_log_record_json_roundtrip(log_datum):
    original = LogRecord(
        timestamp=DateTime(
            date=Date("2026-09-25"),
            time=Time("16:58:24.39"),
        ),
        logDatum=log_datum,
        statusFlags=[],
    )

    json_value = sequence_to_json(original)
    decoded = json_to_sequence(deepcopy(json_value), LogRecord)

    assert decoded == original
    assert sequence_to_json(decoded) == json_value
