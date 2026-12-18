#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Test ReadRange
--------------

Clause 15.8, the server side of ReadRange against a Trend Log buffer, and
the ReadRange-ACK as it goes over the wire.  Trend Log Multiple and Event
Log buffers are read the same way.
"""

from __future__ import annotations

import itertools
from datetime import datetime
from typing import List, Optional

import pytest

from bacpypes3.apdu import (
    APDU,
    APCISequence,
    ErrorRejectAbortNack,
    ReadRangeACK,
    ReadRangeRequest,
    RejectPDU,
)
from bacpypes3.app import Application
from bacpypes3.basetypes import (
    DateTime,
    EventLogRecord,
    EventLogRecordLogDatum,
    LogData,
    LogDataLogData,
    LogMultipleRecord,
    LogRecord,
    LogRecordLogDatum,
    LogStatus,
    Range,
    RangeByPosition,
    RangeBySequenceNumber,
    RangeByTime,
    StatusFlags,
)
from bacpypes3.constructeddata import ListOf
from bacpypes3.debugging import ModuleLogger
from bacpypes3.errors import (
    ExecutionError,
    MissingRequiredParameter,
    ParameterOutOfRange,
)
from bacpypes3.object import (
    DeviceObject,
    EventLogObject,
    TrendLogMultipleObject,
    TrendLogObject,
)
from bacpypes3.pdu import PDU, Address
from bacpypes3.primitivedata import Date, ObjectIdentifier, Time
from bacpypes3.vlan import VirtualNetwork
from bacpypes3.service.object import (
    ReadRangeServices,
    _sequence_numbers,
    _timestamp_value,
)

# some debugging
_debug = 0
_log = ModuleLogger(globals())

TREND_LOG = ObjectIdentifier("trend-log,1")
DEVICE = ObjectIdentifier("device,100")
ADDRESS = Address("1.2.3.4")
MAX_SEQ = 4294967295


def record(hour: int, minute: int = 0) -> LogRecord:
    return LogRecord(
        timestamp=DateTime(datetime(2024, 1, 1, hour, minute)),
        logDatum=LogRecordLogDatum(realValue=float(hour * 100 + minute)),
        statusFlags=StatusFlags([0, 0, 0, 0]),
    )


def trend_log(records: List[LogRecord], total_record_count: Optional[int] = None):
    if total_record_count is None:
        total_record_count = len(records)
    return TrendLogObject(
        objectIdentifier=TREND_LOG,
        objectName="TL",
        enable=True,
        stopWhenFull=False,
        bufferSize=len(records),
        logBuffer=ListOf(LogRecord)(records),
        recordCount=len(records),
        totalRecordCount=total_record_count,
        statusFlags=StatusFlags([0, 0, 0, 0]),
    )


class RangeApplication(ReadRangeServices):
    """
    Just enough of an application to call do_ReadRangeRequest() directly and
    collect the response.
    """

    device_object = None

    def __init__(self, *objs):
        self.objs = {obj.objectIdentifier: obj for obj in objs}
        self.responses = []

    def get_object_id(self, objid):
        return self.objs.get(objid)

    async def response(self, apdu):
        self.responses.append(apdu)


async def read_range(
    obj,
    range_=None,
    prop="log-buffer",
    max_resp: Optional[int] = None,
    objid=TREND_LOG,
) -> ReadRangeACK:
    app = RangeApplication(obj)
    request = ReadRangeRequest(
        objectIdentifier=objid,
        propertyIdentifier=prop,
        range=range_,
        source=ADDRESS,
    )
    if max_resp is not None:
        request.apduMaxResp = max_resp
        request.apduMaxSegs = 0
        request.apduSA = False
    await app.do_ReadRangeRequest(request)
    assert len(app.responses) == 1
    return app.responses[0]


def by_position(ref, count):
    return Range(byPosition=RangeByPosition(referenceIndex=ref, count=count))


def by_sequence(ref, count):
    return Range(
        bySequenceNumber=RangeBySequenceNumber(referenceSequenceNumber=ref, count=count)
    )


def by_time(when, count):
    return Range(byTime=RangeByTime(referenceTime=when, count=count))


def values(ack: ReadRangeACK) -> List[float]:
    return [
        item.logDatum.realValue for item in ack.itemData.cast_out(ListOf(LogRecord))
    ]


def flags(ack: ReadRangeACK) -> List[int]:
    return list(ack.resultFlags)


HOURS = [8, 9, 10, 11, 12]
FIVE = [record(hour) for hour in HOURS]


#
#   helpers
#


def test_sequence_numbers():
    assert _sequence_numbers(5, 5) == [1, 2, 3, 4, 5]
    assert _sequence_numbers(12, 5) == [8, 9, 10, 11, 12]
    assert _sequence_numbers(2, 5) == [MAX_SEQ - 2, MAX_SEQ - 1, MAX_SEQ, 1, 2]
    assert _sequence_numbers(0, 0) == []


def test_timestamp_value():
    assert _timestamp_value(DateTime(datetime(2024, 1, 1, 8))) == datetime(
        2024, 1, 1, 8
    )

    # the day of the week, seconds and hundredths may be unspecified
    loose = DateTime(date=Date((124, 1, 1, 255)), time=Time((8, 30, 255, 255)))
    assert _timestamp_value(loose) == datetime(2024, 1, 1, 8, 30)

    # the date, hour and minute may not
    assert (
        _timestamp_value(DateTime(date=Date((255, 1, 1, 255)), time=Time((8, 0, 0, 0))))
        is None
    )
    assert (
        _timestamp_value(DateTime(date=Date((124, 1, 1, 1)), time=Time((255, 0, 0, 0))))
        is None
    )
    assert _timestamp_value(None) is None


#
#   by position
#


async def test_whole_list():
    ack = await read_range(trend_log(FIVE))
    assert ack.itemCount == 5
    assert values(ack) == [800.0, 900.0, 1000.0, 1100.0, 1200.0]
    assert flags(ack) == [1, 1, 0]
    assert ack.firstSequenceNumber is None


async def test_by_position_forward():
    ack = await read_range(trend_log(FIVE), by_position(2, 2))
    assert values(ack) == [900.0, 1000.0]
    assert flags(ack) == [0, 0, 0]
    assert ack.firstSequenceNumber is None


async def test_by_position_backward_in_list_order():
    ack = await read_range(trend_log(FIVE), by_position(5, -3))
    assert values(ack) == [1000.0, 1100.0, 1200.0]
    assert flags(ack) == [0, 1, 0]


async def test_by_position_runs_off_the_ends():
    ack = await read_range(trend_log(FIVE), by_position(2, -5))
    assert values(ack) == [800.0, 900.0]
    assert flags(ack) == [1, 0, 0]

    ack = await read_range(trend_log(FIVE), by_position(4, 10))
    assert values(ack) == [1100.0, 1200.0]
    assert flags(ack) == [0, 1, 0]


@pytest.mark.parametrize("ref,count", [(6, 1), (6, -1), (0, 1), (0, -1)])
async def test_by_position_missing_reference(ref, count):
    ack = await read_range(trend_log(FIVE), by_position(ref, count))
    assert ack.itemCount == 0
    assert values(ack) == []
    assert flags(ack) == [0, 0, 0]


async def test_empty_buffer():
    ack = await read_range(trend_log([]))
    assert ack.itemCount == 0
    assert flags(ack) == [0, 0, 0]


#
#   by sequence number
#


async def test_by_sequence_number_wrapped_buffer():
    # five records left of the twelve collected, numbered 8 to 12
    obj = trend_log(FIVE, total_record_count=12)

    ack = await read_range(obj, by_sequence(10, 2))
    assert values(ack) == [1000.0, 1100.0]
    assert flags(ack) == [0, 0, 0]
    assert ack.firstSequenceNumber == 10

    ack = await read_range(obj, by_sequence(9, -3))
    assert values(ack) == [800.0, 900.0]
    assert flags(ack) == [1, 0, 0]
    assert ack.firstSequenceNumber == 8

    # records that have been overwritten are not there
    ack = await read_range(obj, by_sequence(3, 2))
    assert ack.itemCount == 0
    assert ack.firstSequenceNumber is None


async def test_by_sequence_number_rollover():
    obj = trend_log(FIVE, total_record_count=2)

    ack = await read_range(obj, by_sequence(MAX_SEQ, 3))
    assert values(ack) == [1000.0, 1100.0, 1200.0]
    assert flags(ack) == [0, 1, 0]
    assert ack.firstSequenceNumber == MAX_SEQ

    ack = await read_range(obj, by_sequence(1, -2))
    assert values(ack) == [1000.0, 1100.0]
    assert ack.firstSequenceNumber == MAX_SEQ


#
#   by time
#


async def test_by_time_is_strict():
    obj = trend_log(FIVE)
    ten = DateTime(datetime(2024, 1, 1, 10))

    ack = await read_range(obj, by_time(ten, 2))
    assert values(ack) == [1100.0, 1200.0]
    assert flags(ack) == [0, 1, 0]
    assert ack.firstSequenceNumber == 4

    ack = await read_range(obj, by_time(ten, -2))
    assert values(ack) == [800.0, 900.0]
    assert flags(ack) == [1, 0, 0]
    assert ack.firstSequenceNumber == 1


async def test_by_time_nothing_newer():
    ack = await read_range(
        trend_log(FIVE), by_time(DateTime(datetime(2024, 1, 1, 13)), 2)
    )
    assert ack.itemCount == 0
    assert flags(ack) == [0, 0, 0]
    assert ack.firstSequenceNumber is None


async def test_by_time_unspecified_day_of_week():
    when = DateTime(date=Date((124, 1, 1, 255)), time=Time((9, 30, 0, 0)))
    ack = await read_range(trend_log(FIVE), by_time(when, 1))
    assert values(ack) == [1000.0]


async def test_by_time_clock_went_backwards():
    # the run stays contiguous in buffer order so the client can keep
    # reading by sequence number
    records = [record(8), record(9), record(7), record(10)]
    ack = await read_range(
        trend_log(records), by_time(DateTime(datetime(2024, 1, 1, 8, 30)), 3)
    )
    assert values(ack) == [900.0, 700.0, 1000.0]
    assert ack.firstSequenceNumber == 2


async def test_by_time_wildcard_reference():
    when = DateTime(date=Date((255, 255, 255, 255)), time=Time((255, 255, 255, 255)))
    with pytest.raises(ParameterOutOfRange):
        await read_range(trend_log(FIVE), by_time(when, 1))


#
#   errors
#


@pytest.mark.parametrize(
    "range_", [by_position(1, 0), by_sequence(1, 0)], ids=["position", "sequence"]
)
async def test_zero_count(range_):
    with pytest.raises(ParameterOutOfRange):
        await read_range(trend_log(FIVE), range_)


async def test_missing_range_choice():
    with pytest.raises(MissingRequiredParameter):
        await read_range(trend_log(FIVE), Range())


async def test_unknown_object():
    with pytest.raises(ExecutionError) as exc_info:
        await read_range(trend_log(FIVE), objid=ObjectIdentifier("trend-log,2"))
    assert exc_info.value.args == ("object", "unknownObject")


async def test_unknown_property():
    with pytest.raises(ExecutionError) as exc_info:
        await read_range(trend_log(FIVE), prop="present-value")
    assert exc_info.value.args == ("property", "unknownProperty")


async def test_property_is_not_a_list():
    with pytest.raises(ExecutionError) as exc_info:
        await read_range(trend_log(FIVE), prop="object-name")
    assert exc_info.value.args == ("services", "propertyIsNotAList")


async def test_plain_list_has_no_sequence_numbers():
    device = DeviceObject(
        objectIdentifier=DEVICE, objectName="dev", deviceAddressBinding=[]
    )

    ack = await read_range(
        device, by_position(1, 1), prop="device-address-binding", objid=DEVICE
    )
    assert ack.itemCount == 0

    for range_ in (by_sequence(1, 1), by_time(DateTime(datetime(2024, 1, 1)), 1)):
        with pytest.raises(ExecutionError) as exc_info:
            await read_range(
                device, range_, prop="device-address-binding", objid=DEVICE
            )
        assert exc_info.value.args == ("services", "datatypeNotSupported")


#
#   fitting the response
#


def encode_ack(ack: ReadRangeACK) -> bytes:
    """Encode the ACK the way the application service access point does."""
    ack.apduInvokeID = 1
    apdu = ack.encode()
    apdu.apduSeg = False
    apdu.apduMor = False
    return apdu.encode().pduData


async def test_truncated_to_fit_forward():
    records = [record(8, minute) for minute in range(20)]

    # max APDU length 50 octets, no segmentation
    ack = await read_range(trend_log(records), max_resp=0)
    assert 0 < ack.itemCount < 20
    assert values(ack) == [800.0 + minute for minute in range(ack.itemCount)]
    assert flags(ack) == [1, 0, 1]
    assert len(encode_ack(ack)) <= 50

    # one more item would not have fit
    bigger = await read_range(
        trend_log(records), by_position(1, ack.itemCount + 1), max_resp=0
    )
    assert bigger.itemCount == ack.itemCount


async def test_truncated_to_fit_backward():
    records = [record(8, minute) for minute in range(20)]
    ack = await read_range(trend_log(records), by_sequence(20, -20), max_resp=0)
    assert 0 < ack.itemCount < 20

    # keeps the items next to the reference
    assert values(ack) == [800.0 + minute for minute in range(20 - ack.itemCount, 20)]
    assert flags(ack) == [0, 1, 1]
    assert ack.firstSequenceNumber == 21 - ack.itemCount
    assert len(encode_ack(ack)) <= 50


async def test_fits_without_truncation():
    ack = await read_range(trend_log(FIVE), max_resp=5)
    assert ack.itemCount == 5
    assert flags(ack) == [1, 1, 0]


#
#   on the wire
#


@pytest.mark.parametrize("count", [0, 1, 3])
async def test_ack_round_trip(count):
    obj = trend_log(FIVE[:count], total_record_count=count)
    ack = await read_range(obj, by_sequence(1, 5) if count else None)

    result = APCISequence.decode(APDU.decode(PDU(encode_ack(ack))))
    assert isinstance(result, ReadRangeACK)
    assert result.itemCount == count
    assert values(result) == [hour * 100.0 for hour in HOURS[:count]]
    assert list(result.resultFlags) == ([1, 1, 0] if count else [0, 0, 0])
    assert result.firstSequenceNumber == (1 if count else None)


#
#   other log buffers, Trend Log Multiple and Event Log records have a
#   timestamp too
#

TREND_LOG_MULTIPLE = ObjectIdentifier("trend-log-multiple,1")
EVENT_LOG = ObjectIdentifier("event-log,1")


def multiple_record(hour: int, minute: int = 0) -> LogMultipleRecord:
    return LogMultipleRecord(
        timestamp=DateTime(datetime(2024, 1, 1, hour, minute)),
        logData=LogData(
            logData=[
                LogDataLogData(realValue=float(hour * 100 + minute)),
                LogDataLogData(booleanValue=True),
            ]
        ),
    )


def status_record(hour: int) -> LogMultipleRecord:
    return LogMultipleRecord(
        timestamp=DateTime(datetime(2024, 1, 1, hour)),
        logData=LogData(logStatus=LogStatus([0, 1, 0])),
    )


def trend_log_multiple(
    records: List[LogMultipleRecord], total_record_count: Optional[int] = None
):
    if total_record_count is None:
        total_record_count = len(records)
    return TrendLogMultipleObject(
        objectIdentifier=TREND_LOG_MULTIPLE,
        objectName="TLM",
        enable=True,
        stopWhenFull=False,
        bufferSize=len(records),
        logBuffer=ListOf(LogMultipleRecord)(records),
        recordCount=len(records),
        totalRecordCount=total_record_count,
        statusFlags=StatusFlags([0, 0, 0, 0]),
    )


def multiple_values(ack: ReadRangeACK) -> List[Optional[float]]:
    """The first value of each record, None for a log status record."""
    return [
        item.logData.logData[0].realValue if item.logData.logData else None
        for item in ack.itemData.cast_out(ListOf(LogMultipleRecord))
    ]


FIVE_MULTIPLE = [multiple_record(hour) for hour in HOURS]


async def test_trend_log_multiple_by_position():
    obj = trend_log_multiple(FIVE_MULTIPLE)

    ack = await read_range(obj, by_position(2, 2), objid=TREND_LOG_MULTIPLE)
    assert multiple_values(ack) == [900.0, 1000.0]
    assert flags(ack) == [0, 0, 0]
    assert ack.firstSequenceNumber is None

    ack = await read_range(obj, by_position(5, -2), objid=TREND_LOG_MULTIPLE)
    assert multiple_values(ack) == [1100.0, 1200.0]
    assert flags(ack) == [0, 1, 0]


async def test_trend_log_multiple_by_sequence_number_rollover():
    obj = trend_log_multiple(FIVE_MULTIPLE, total_record_count=2)

    ack = await read_range(obj, by_sequence(MAX_SEQ, 3), objid=TREND_LOG_MULTIPLE)
    assert multiple_values(ack) == [1000.0, 1100.0, 1200.0]
    assert flags(ack) == [0, 1, 0]
    assert ack.firstSequenceNumber == MAX_SEQ


async def test_trend_log_multiple_by_time():
    obj = trend_log_multiple(
        [multiple_record(8), status_record(9), multiple_record(10)]
    )
    half_past_eight = DateTime(datetime(2024, 1, 1, 8, 30))

    # a log status record is an item like any other
    ack = await read_range(obj, by_time(half_past_eight, 5), objid=TREND_LOG_MULTIPLE)
    assert multiple_values(ack) == [None, 1000.0]
    assert flags(ack) == [0, 1, 0]
    assert ack.firstSequenceNumber == 2

    ack = await read_range(obj, by_time(half_past_eight, -5), objid=TREND_LOG_MULTIPLE)
    assert multiple_values(ack) == [800.0]
    assert flags(ack) == [1, 0, 0]
    assert ack.firstSequenceNumber == 1


async def test_trend_log_multiple_truncated_round_trip():
    obj = trend_log_multiple([multiple_record(8, minute) for minute in range(20)])

    # max APDU length 50 octets, no segmentation
    ack = await read_range(obj, max_resp=0, objid=TREND_LOG_MULTIPLE)
    assert 0 < ack.itemCount < 20
    assert flags(ack) == [1, 0, 1]

    encoded = encode_ack(ack)
    assert len(encoded) <= 50

    result = APCISequence.decode(APDU.decode(PDU(encoded)))
    assert isinstance(result, ReadRangeACK)
    assert multiple_values(result) == [
        800.0 + minute for minute in range(ack.itemCount)
    ]


async def test_event_log_by_time():
    records = [
        EventLogRecord(
            timestamp=DateTime(datetime(2024, 1, 1, hour)),
            logDatum=EventLogRecordLogDatum(timeChange=1.0),
        )
        for hour in (8, 9, 10)
    ]
    obj = EventLogObject(
        objectIdentifier=EVENT_LOG,
        objectName="EL",
        enable=True,
        stopWhenFull=False,
        bufferSize=len(records),
        logBuffer=ListOf(EventLogRecord)(records),
        recordCount=len(records),
        totalRecordCount=len(records),
        statusFlags=StatusFlags([0, 0, 0, 0]),
    )

    ack = await read_range(
        obj, by_time(DateTime(datetime(2024, 1, 1, 8, 30)), 5), objid=EVENT_LOG
    )
    items = ack.itemData.cast_out(ListOf(EventLogRecord))
    assert [_timestamp_value(item.timestamp).hour for item in items] == [9, 10]
    assert flags(ack) == [0, 1, 0]
    assert ack.firstSequenceNumber == 2


#
#   through the stack, a client and a device on a virtual network
#

_network_counter = itertools.count(1)


def _device(instance: int, segmentation: str, max_apdu: int) -> dict:
    return {
        "object-identifier": f"device,{instance}",
        "object-name": f"device-{instance}",
        "object-type": "device",
        "apdu-segment-timeout": 1000,
        "apdu-timeout": 3000,
        "application-software-version": "1.0",
        "database-revision": 1,
        "firmware-revision": "N/A",
        "max-apdu-length-accepted": max_apdu,
        "model-name": "N/A",
        "number-of-apdu-retries": 3,
        "protocol-revision": 31,
        "protocol-version": 1,
        "segmentation-supported": segmentation,
        "system-status": "operational",
        "vendor-identifier": 999,
        "vendor-name": "BACpypes",
    }


def _port(network_name: str, mac_address: str) -> dict:
    return {
        "object-identifier": "network-port,1",
        "object-name": "NetworkPort-1",
        "object-type": "network-port",
        "changes-pending": False,
        "mac-address": mac_address,
        "network-interface-name": network_name,
        "network-type": "virtual",
        "out-of-service": False,
        "protocol-level": "bacnet-application",
        "reliability": "no-fault-detected",
    }


@pytest.fixture
async def stack():
    """
    Build a device with a Trend Log of 500 records (sequence numbers 701 to
    1200) and a function that builds clients for it.
    """
    network_name = f"read-range-test-{next(_network_counter)}"
    VirtualNetwork(network_name)

    device = Application.from_json(
        [_device(997, "segmented-both", 1024), _port(network_name, "0x03")]
    )
    records = [record(8 + minute // 60, minute % 60) for minute in range(500)]
    device.add_object(trend_log(records, total_record_count=1200))

    apps = [device]
    macs = itertools.count(4)

    def client(segmentation="segmented-both", max_apdu=1024):
        app = Application.from_json(
            [
                _device(next(macs) + 100, segmentation, max_apdu),
                _port(network_name, f"0x{next(macs):02x}"),
            ]
        )
        apps.append(app)
        return app

    try:
        yield Address("0x03"), client
    finally:
        for app in apps:
            app.close()
        VirtualNetwork._networks.pop(network_name, None)


async def test_stack_read_range(stack):
    address, client = stack
    app = client()

    value = await app.read_range(
        address, TREND_LOG, "log-buffer", range_params=("p", 1, None, None, 3)
    )
    assert [item.logDatum.realValue for item in value] == [800.0, 801.0, 802.0]

    value = await app.read_range(
        address, TREND_LOG, "log-buffer", range_params=("s", 1200, None, None, -2)
    )
    assert [item.logDatum.realValue for item in value] == [1618.0, 1619.0]

    value = await app.read_range(
        address,
        TREND_LOG,
        "log-buffer",
        range_params=("t", None, "2024-01-01", "09:00:00", 1),
    )
    assert [item.logDatum.realValue for item in value] == [901.0]


async def test_stack_whole_buffer_segmented(stack):
    address, client = stack
    app = client()

    value = await app.read_range(address, TREND_LOG, "log-buffer")
    assert len(value) == 500


async def test_stack_truncated_without_segmentation(stack):
    address, client = stack
    app = client(segmentation="no-segmentation", max_apdu=480)

    value = await app.read_range(address, TREND_LOG, "log-buffer")
    assert 0 < len(value) < 500
    assert [item.logDatum.realValue for item in value[:2]] == [800.0, 801.0]


async def test_stack_errors(stack):
    address, client = stack
    app = client()

    with pytest.raises(ErrorRejectAbortNack) as exc_info:
        await app.read_range(address, TREND_LOG, "object-name")
    assert exc_info.value.errorCode.attr == "propertyIsNotAList"

    with pytest.raises(ErrorRejectAbortNack) as exc_info:
        await app.read_range(
            address, TREND_LOG, "log-buffer", range_params=("p", 1, None, None, 0)
        )
    assert isinstance(exc_info.value, RejectPDU)


#
#   log buffer stores
#


def _local_trend_log(store, records: List[LogRecord], total_record_count: int):
    from bacpypes3.local.trendlog import TrendLogObject as LocalTrendLogObject

    return LocalTrendLogObject(
        log_buffer=store,
        objectIdentifier=TREND_LOG,
        objectName="TL",
        enable=True,
        stopWhenFull=False,
        bufferSize=len(records),
        logBuffer=records,
        totalRecordCount=total_record_count,
    )


def _store(kind: str):
    from bacpypes3.local.logbuffer import ListLogBuffer, SQLiteLogBuffer

    return ListLogBuffer() if kind == "list" else SQLiteLogBuffer(":memory:")


# the clock went backwards in the middle, and the total wrapped around
_STORE_RECORDS = [record(8 + minute // 60, minute % 60) for minute in range(40)]
_STORE_RECORDS[20:23] = [record(7, 0), record(7, 30), record(9, 5)]
_STORE_TOTAL = 15


@pytest.mark.parametrize("kind", ["list", "sqlite"])
@pytest.mark.parametrize(
    "range_, max_resp",
    [
        (None, None),
        (None, 1),
        (by_position(1, 5), None),
        (by_position(40, -5), None),
        (by_position(50, 1), None),
        (by_sequence(MAX_SEQ, 4), None),
        (by_sequence(3, -6), None),
        (by_sequence(16, 1), None),
        (by_sequence(0, 1), None),
        (by_time(DateTime(datetime(2024, 1, 1, 7, 15)), 3), None),
        (by_time(DateTime(datetime(2024, 1, 1, 8, 10)), -4), None),
        (by_time(DateTime(datetime(2024, 1, 1, 6, 0)), -4), None),
        (by_time(DateTime(datetime(2024, 1, 1, 8, 30)), 50), 1),
        (by_time(DateTime(datetime(2154, 12, 31, 23, 59, 59)), -1), None),
    ],
)
async def test_store_matches_plain_list(kind, range_, max_resp):
    """A local log with a store answers the same as a plain list does."""
    expected = await read_range(
        trend_log(list(_STORE_RECORDS), total_record_count=_STORE_TOTAL),
        range_,
        max_resp=max_resp,
    )
    actual = await read_range(
        _local_trend_log(_store(kind), list(_STORE_RECORDS), _STORE_TOTAL),
        range_,
        max_resp=max_resp,
    )

    assert actual.itemCount == expected.itemCount
    assert flags(actual) == flags(expected)
    assert actual.firstSequenceNumber == expected.firstSequenceNumber
    assert values(actual) == values(expected)
