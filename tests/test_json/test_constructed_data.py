"""Tests for JSON encoding and decoding of BACnet constructed data."""

from copy import deepcopy

import pytest

from bacpypes3.basetypes import (
    BinaryPV,
    DailySchedule,
    DateTime,
    LogRecord,
    LogRecordLogDatum,
    NameValue,
    TimeValue,
)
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


@pytest.mark.parametrize(
    "value",
    [
        TimeValue(time=Time("08:00:00.00"), value=Real(21.5)),
        TimeValue(time=Time("08:00:00.00"), value=Boolean(True)),
        TimeValue(time=Time("08:00:00.00"), value=Null(())),
        DailySchedule(
            daySchedule=[
                TimeValue(time=Time("08:00:00.00"), value=BinaryPV("active")),
                TimeValue(time=Time("17:00:00.00"), value=Null(())),
            ]
        ),
        NameValue(name="setpoint", value=Real(21.5)),
    ],
    ids=["real", "boolean", "null", "daily-schedule", "name-value"],
)
def test_any_atomic_json_roundtrip(value):
    json_value = sequence_to_json(value)
    decoded = json_to_sequence(deepcopy(json_value), type(value))

    assert decoded == value
    assert sequence_to_json(decoded) == json_value
