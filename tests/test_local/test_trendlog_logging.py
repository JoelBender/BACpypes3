"""
Test Trend Log acquisition
--------------------------

Polled, COV, and triggered logging of a local object property, the enable
flag and the start/stop time window, using the virtual clock.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from bacpypes3.basetypes import ClientCOV, DateTime, LoggingType
from bacpypes3.local.trendlog import TrendLogObject
from bacpypes3.primitivedata import Boolean, Real

from .trendlog_support import (
    BASE_TIME,
    STORES,
    analog_value,
    data_records,
    describe_all,
    local_app,
    make_store,
    seconds,
    settle,
    source,
    use_virtual_time,
)


@pytest.fixture(params=STORES)
def store(request):
    return make_store(request.param)


@pytest.fixture
async def clock(monkeypatch, clocked_test):
    use_virtual_time(monkeypatch)
    yield clocked_test


def at(offset: float) -> DateTime:
    """A BACnetDateTime some seconds after the start of the virtual clock."""
    return DateTime(datetime.fromtimestamp(BASE_TIME + offset))


async def setup(store, av_kwargs=None, **kwargs):
    app = local_app()
    av = analog_value(**(av_kwargs or {}))
    app.add_object(av)
    params = dict(
        objectIdentifier=("trend-log", 1),
        objectName="tl",
        enable=True,
        bufferSize=100,
        logDeviceObjectProperty=source(),
        loggingType=LoggingType.polled,
        logInterval=1000,
    )
    params.update(kwargs)
    tl = TrendLogObject(log_buffer=store, **params)
    app.add_object(tl)
    await settle()
    return app, av, tl


async def test_polled(store, clock):
    app, av, tl = await setup(store)
    av.presentValue = 1.0

    # nothing is taken when logging starts
    assert describe_all(tl) == []

    await clock(35)
    assert describe_all(tl) == [1.0, 1.0, 1.0]
    assert [seconds(r) for r in tl.log_buffer] == [10, 20, 30]
    assert list(tl.log_buffer[0].statusFlags) == [0, 0, 0, 0]

    app.delete_object(tl)


async def test_polled_aligned(store, clock):
    # every minute, five seconds after the minute
    app, av, tl = await setup(
        store, logInterval=6000, alignIntervals=True, intervalOffset=500
    )
    await clock(200)
    assert [seconds(r) for r in tl.log_buffer] == [5, 65, 125, 185]

    app.delete_object(tl)


async def test_polled_interval_change(store, clock):
    app, av, tl = await setup(store)
    await clock(25)
    tl.logInterval = 500
    await clock(16)
    assert [seconds(r) for r in tl.log_buffer] == [10, 20, 30, 35, 40]

    app.delete_object(tl)


async def test_enable(store, clock):
    app, av, tl = await setup(store, enable=False)
    await clock(30)
    assert describe_all(tl) == []

    await tl.write_property("enable", Boolean(True))
    await clock(25)
    await tl.write_property("enable", Boolean(False))
    await clock(30)

    assert describe_all(tl) == [("status",), 0.0, 0.0, ("status", "disabled")]
    assert [seconds(r) for r in tl.log_buffer] == [30, 40, 50, 55]

    app.delete_object(tl)


async def test_start_stop_window(store, clock):
    app, av, tl = await setup(
        store, logInterval=3000, startTime=at(100), stopTime=at(200)
    )
    await clock(300)

    assert describe_all(tl) == [
        ("status",),
        0.0,
        0.0,
        0.0,
        ("status", "disabled"),
    ]
    assert [seconds(r) for r in tl.log_buffer] == [100, 130, 160, 190, 200]

    app.delete_object(tl)


async def test_wildcard_window_ignored(store, clock):
    start = at(100)
    start.time = (255, 255, 255, 255)
    app, av, tl = await setup(store, startTime=start)
    await clock(15)
    assert describe_all(tl) == [0.0]

    app.delete_object(tl)


async def test_move_stop_time(store, clock):
    app, av, tl = await setup(store, stopTime=at(1000))
    await clock(15)
    tl.stopTime = at(10)
    await clock(30)
    assert describe_all(tl) == [0.0, ("status", "disabled")]
    assert seconds(tl.log_buffer[-1]) == 15

    app.delete_object(tl)


async def test_local_cov(store, clock):
    app, av, tl = await setup(store, loggingType=LoggingType.cov, logInterval=0)
    av.presentValue = 1.0
    await clock(60)
    av.presentValue = 2.0
    await av.write_property("presentValue", Real(3.0))

    assert describe_all(tl) == [1.0, 2.0, 3.0]
    assert [seconds(r) for r in tl.log_buffer] == [0, 60, 60]

    app.delete_object(tl)


async def test_local_cov_interval_zero(store, clock):
    # polled with a zero interval is the old way to ask for COV
    app, av, tl = await setup(store, logInterval=0)
    av.presentValue = 1.0
    await clock(60)
    assert describe_all(tl) == [1.0]

    app.delete_object(tl)


async def test_local_cov_increment(store, clock):
    app, av, tl = await setup(
        store,
        av_kwargs={"covIncrement": 0.5},
        loggingType=LoggingType.cov,
    )
    for value in (0.2, 0.6, 0.9, 1.0, 1.1, 0.4):
        av.presentValue = value

    assert describe_all(tl) == [
        pytest.approx(0.6),
        pytest.approx(1.1),
        pytest.approx(0.4),
    ]

    app.delete_object(tl)


async def test_client_cov_increment(store, clock):
    app, av, tl = await setup(
        store,
        av_kwargs={"covIncrement": 0.1},
        loggingType=LoggingType.cov,
        clientCovIncrement=ClientCOV(realIncrement=2.0),
    )
    for value in (1.0, 2.5, 3.0, 4.5):
        av.presentValue = value

    assert describe_all(tl) == [2.5, 4.5]

    app.delete_object(tl)


async def test_local_cov_status_flags(store, clock):
    app, av, tl = await setup(store, loggingType=LoggingType.cov)
    av.outOfService = True
    assert describe_all(tl) == [0.0]
    assert list(tl.log_buffer[0].statusFlags) == [0, 0, 0, 1]

    app.delete_object(tl)


async def test_local_cov_disabled(store, clock):
    app, av, tl = await setup(store, loggingType=LoggingType.cov, enable=False)
    av.presentValue = 1.0
    assert describe_all(tl) == []

    tl.enable = True
    av.presentValue = 2.0
    tl.enable = False
    av.presentValue = 3.0
    assert describe_all(tl) == [("status",), 2.0, ("status", "disabled")]

    app.delete_object(tl)


async def test_triggered(store, clock):
    app, av, tl = await setup(store, loggingType=LoggingType.triggered)
    await clock(30)
    assert describe_all(tl) == []

    av.presentValue = 5.0
    await tl.write_property("trigger", Boolean(True))
    await settle()
    assert describe_all(tl) == [5.0]
    assert not tl.trigger

    await clock(10)
    tl.trigger = True
    await settle()
    assert describe_all(tl) == [5.0, 5.0]
    assert [seconds(r) for r in tl.log_buffer] == [30, 40]
    assert not tl.trigger

    app.delete_object(tl)


async def test_trigger_while_polling(store, clock):
    app, av, tl = await setup(store)
    await clock(5)
    tl.trigger = True
    await clock(10)
    assert [seconds(r) for r in tl.log_buffer] == [5, 10]

    app.delete_object(tl)


async def test_trigger_when_disabled(store, clock):
    app, av, tl = await setup(store, loggingType=LoggingType.triggered, enable=False)
    tl.trigger = True
    await settle()
    assert describe_all(tl) == []
    assert not tl.trigger

    app.delete_object(tl)


async def test_missing_source_object(store, clock):
    app, av, tl = await setup(
        store, logDeviceObjectProperty=source(object_identifier="analog-value,99")
    )
    await clock(15)
    assert describe_all(tl) == [("failure", "unknownObject")]

    app.delete_object(tl)


async def test_missing_source_object_cov(store, clock):
    app, av, tl = await setup(
        store,
        loggingType=LoggingType.cov,
        logDeviceObjectProperty=source(object_identifier="analog-value,99"),
    )
    assert describe_all(tl) == [("failure", "unknownObject")]

    app.delete_object(tl)


async def test_array_index(store, clock):
    app, av, tl = await setup(
        store,
        logDeviceObjectProperty=source(
            object_identifier="device,1", property_identifier="object-list"
        ),
    )
    tl.logDeviceObjectProperty = source(
        object_identifier="device,1",
        property_identifier="object-list",
        array_index=0,
    )
    await clock(15)
    assert describe_all(tl) == [("unsignedValue", 3)]

    app.delete_object(tl)


async def test_change_source(store, clock):
    app, av, tl = await setup(store, loggingType=LoggingType.cov)
    av2 = analog_value(instance=2, value=10.0)
    app.add_object(av2)
    tl.logDeviceObjectProperty = source(object_identifier="analog-value,2")

    av.presentValue = 1.0
    av2.presentValue = 11.0
    assert describe_all(tl) == [11.0]

    app.delete_object(tl)


async def test_delete_stops_logging(store, clock):
    app, av, tl = await setup(store, stopTime=at(1000))
    await clock(15)
    app.delete_object(tl)
    assert tl._poll_handle is None
    assert tl._window_handle is None

    await clock(100)
    assert tl._app is None


async def test_record_no_source(store, clock):
    app, av, tl = await setup(store, logDeviceObjectProperty=None)
    await clock(30)
    assert describe_all(tl) == []
    tl.record(1.0)
    assert describe_all(tl) == [1.0]
    assert [seconds(r) for r in data_records(tl)] == [30]

    app.delete_object(tl)
