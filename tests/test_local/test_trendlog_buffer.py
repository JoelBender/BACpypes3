"""
Test Trend Log buffer management
--------------------------------

Records are added to the log buffer store, the oldest ones are dropped when
it is full, and the counters follow along (Clause 12.25.13 - 12.25.18).
These run against both stores.
"""

from __future__ import annotations

import pytest

from bacpypes3.basetypes import (
    DateTime,
    ErrorType,
    LogRecord,
    LogRecordLogDatum,
    StatusFlags,
)
from bacpypes3.constructeddata import Any, ArrayOf
from bacpypes3.errors import ExecutionError, PropertyError
from bacpypes3.local.logbuffer import SQLiteLogBuffer
from bacpypes3.local.trendlog import (
    MAX_RECORD_NUMBER,
    TrendLogObject,
    log_datum,
)
from bacpypes3.primitivedata import (
    BitString,
    Boolean,
    CharacterString,
    Double,
    Enumerated,
    Integer,
    Null,
    Real,
    Unsigned,
)

from .trendlog_support import (
    STORES,
    describe_all,
    local_app,
    make_store,
    settle,
    use_virtual_time,
)


async def trend_log(store, **kwargs) -> TrendLogObject:
    """A trend log without a source that is enabled, added to an application."""
    app = local_app()
    params = dict(
        objectIdentifier=("trend-log", 1),
        objectName="tl",
        enable=True,
        bufferSize=5,
    )
    params.update(kwargs)
    tl = TrendLogObject(log_buffer=store, **params)
    app.add_object(tl)
    await settle()
    return tl


@pytest.fixture(params=STORES)
def store(request):
    return make_store(request.param)


@pytest.fixture(autouse=True)
async def virtual_time(monkeypatch, clocked_test):
    use_virtual_time(monkeypatch)
    yield clocked_test


async def test_append(store):
    tl = await trend_log(store)
    for value in (1.0, 2.0, 3.0):
        tl.record(value)

    assert describe_all(tl) == [1.0, 2.0, 3.0]
    assert tl.recordCount == 3
    assert tl.totalRecordCount == 3
    assert len(tl.logBuffer) == 3


async def test_oldest_records_dropped(store):
    tl = await trend_log(store, bufferSize=3)
    for value in range(1, 6):
        tl.record(float(value))

    assert describe_all(tl) == [3.0, 4.0, 5.0]
    assert tl.recordCount == 3
    assert tl.totalRecordCount == 5
    assert tl.enable


async def test_total_record_count_rollover(store):
    tl = await trend_log(store, totalRecordCount=MAX_RECORD_NUMBER - 1)
    totals = []
    for value in range(3):
        tl.record(float(value))
        totals.append(int(tl.totalRecordCount))

    assert totals == [MAX_RECORD_NUMBER, 1, 2]


async def test_purge(store):
    tl = await trend_log(store)
    tl.record(1.0)
    tl.record(2.0)

    tl.purge()
    assert describe_all(tl) == [("status", "purged")]
    assert tl.recordCount == 1
    assert tl.totalRecordCount == 3


async def test_write_record_count_zero_purges_an_empty_buffer(store):
    tl = await trend_log(store, enable=False)
    assert tl.recordCount == 0

    # the value doesn't change, it still purges
    await tl.write_property("recordCount", Unsigned(0))
    assert describe_all(tl) == [("status", "disabled", "purged")]
    assert tl.recordCount == 1


async def test_assign_record_count_zero_purges(store):
    tl = await trend_log(store)
    tl.record(1.0)
    tl.recordCount = 0
    assert describe_all(tl) == [("status", "purged")]


async def test_write_record_count_not_zero(store):
    tl = await trend_log(store)
    with pytest.raises(PropertyError) as exc_info:
        await tl.write_property("recordCount", Unsigned(3))
    assert exc_info.value.errorCode == "valueOutOfRange"


async def test_write_log_buffer_denied(store):
    tl = await trend_log(store)
    with pytest.raises(PropertyError) as exc_info:
        await tl.write_property("logBuffer", [])
    assert exc_info.value.errorCode == "writeAccessDenied"


async def test_shrink_buffer_size(store):
    tl = await trend_log(store)
    for value in range(1, 6):
        tl.record(float(value))

    tl.bufferSize = 2
    assert describe_all(tl) == [4.0, 5.0]
    assert tl.recordCount == 2
    assert tl.totalRecordCount == 5


async def test_stop_when_full(store):
    tl = await trend_log(store, bufferSize=4, stopWhenFull=True)
    for value in range(1, 10):
        tl.record(float(value))

    # the fourth data record fills the buffer, the log-disabled record that
    # follows pushes out the oldest one
    assert not tl.enable
    assert describe_all(tl) == [2.0, 3.0, 4.0, ("status", "disabled")]
    assert tl.recordCount == 4
    assert tl.totalRecordCount == 5

    # nothing more is recorded
    assert tl.record(10.0) is None

    # enabling a full log that stops when full fails
    with pytest.raises(ExecutionError) as exc_info:
        await tl.write_property("enable", Boolean(True))
    assert exc_info.value.errorCode == "logBufferFull"

    # purging makes room again
    await tl.write_property("recordCount", Unsigned(0))
    await tl.write_property("enable", Boolean(True))
    assert tl.enable
    assert describe_all(tl) == [("status", "disabled", "purged"), ("status",)]


async def test_records_since_notification(store):
    tl = await trend_log(store, recordsSinceNotification=0, lastNotifyRecord=0)
    for value in range(4):
        tl.record(float(value))
    assert tl.recordsSinceNotification == 4

    tl.lastNotifyRecord = 3
    assert tl.recordsSinceNotification == 1


async def test_records_since_notification_wraps(store):
    tl = await trend_log(
        store,
        totalRecordCount=MAX_RECORD_NUMBER - 1,
        recordsSinceNotification=0,
        lastNotifyRecord=MAX_RECORD_NUMBER - 1,
    )
    tl.record(1.0)
    tl.record(2.0)
    assert tl.totalRecordCount == 1
    assert tl.recordsSinceNotification == 2


async def test_initial_log_buffer(store):
    records = [
        LogRecord(timestamp=_timestamp(), logDatum=LogRecordLogDatum(realValue=v))
        for v in (0.0, 1.0, 2.0)
    ]
    tl = await trend_log(store, logBuffer=records, bufferSize=10)
    assert describe_all(tl) == [0.0, 1.0, 2.0]
    assert tl.recordCount == 3
    assert tl.totalRecordCount == 3


async def test_initial_log_buffer_and_total(store):
    records = [
        LogRecord(timestamp=_timestamp(), logDatum=LogRecordLogDatum(realValue=v))
        for v in (0.0, 1.0, 2.0)
    ]
    tl = await trend_log(store, logBuffer=records, totalRecordCount=50)
    assert tl.recordCount == 3
    assert tl.totalRecordCount == 50


async def test_log_buffer_property_is_a_copy(store):
    tl = await trend_log(store)
    tl.record(1.0)
    log_buffer = tl.logBuffer
    log_buffer.append(log_buffer[0])
    assert tl.recordCount == 1
    assert len(tl.logBuffer) == 1


async def test_sqlite_persistence(tmp_path):
    path = str(tmp_path / "trendlog.db")

    tl = await trend_log(SQLiteLogBuffer(path))
    for value in (1.0, 2.0, 3.0):
        tl.record(value)
    tl._app.delete_object(tl)

    # a new application, the same database
    tl = await trend_log(SQLiteLogBuffer(path))
    assert describe_all(tl) == [1.0, 2.0, 3.0, ("status", "interrupted")]
    assert tl.recordCount == 4
    assert tl.totalRecordCount == 4

    tl.record(4.0)
    assert tl.totalRecordCount == 5


async def test_sqlite_tables_per_object(tmp_path):
    path = str(tmp_path / "trendlog.db")
    tl1 = await trend_log(SQLiteLogBuffer(path))
    tl2 = await trend_log(SQLiteLogBuffer(path), objectIdentifier=("trend-log", 2))
    tl1.record(1.0)
    tl2.record(2.0)
    tl2.record(3.0)

    assert describe_all(tl1) == [1.0]
    assert describe_all(tl2) == [2.0, 3.0]
    assert tl1.log_buffer.table == "trendLog_1"
    assert tl2.log_buffer.table == "trendLog_2"


#
#   log_datum
#


@pytest.mark.parametrize(
    "value, choice",
    [
        (Boolean(True), "booleanValue"),
        (True, "booleanValue"),
        (Real(1.5), "realValue"),
        (1.5, "realValue"),
        (Enumerated(3), "enumeratedValue"),
        (Unsigned(7), "unsignedValue"),
        (7, "unsignedValue"),
        (Integer(-7), "integerValue"),
        (-7, "integerValue"),
        (BitString([1, 0, 1]), "bitstringValue"),
        (Null(()), "nullValue"),
        (None, "nullValue"),
        (Double(1.5), "anyValue"),
        (CharacterString("hello"), "anyValue"),
        ("hello", "anyValue"),
        (ErrorType(errorClass="object", errorCode="unknownObject"), "failure"),
        (PropertyError("unknownProperty"), "failure"),
        (ArrayOf(Unsigned)([1, 2]), "anyValue"),
    ],
    ids=lambda value: value if type(value) is str else type(value).__name__,
)
def test_log_datum(value, choice):
    datum = log_datum(value)
    assert datum._choice == choice

    # it encodes and decodes
    record = LogRecord(
        timestamp=_timestamp(),
        logDatum=datum,
        statusFlags=StatusFlags([0, 0, 0, 0]),
    )
    decoded = LogRecord.decode(record.encode())
    assert decoded.logDatum._choice == choice


def test_log_datum_any_value_round_trip():
    datum = log_datum(CharacterString("hello"))
    assert isinstance(datum.anyValue, Any)
    assert datum.anyValue.cast_out(CharacterString) == "hello"


def test_log_datum_failure_codes():
    datum = log_datum(PropertyError("unknownProperty"))
    assert datum.failure.errorClass.attr == "property"
    assert datum.failure.errorCode.attr == "unknownProperty"


def _timestamp() -> DateTime:
    return DateTime.now(1.7e9)
