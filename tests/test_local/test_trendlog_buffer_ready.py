"""
Test BUFFER_READY intrinsic reporting
-------------------------------------

A Trend Log with intrinsic reporting sends a BUFFER_READY notification
(a NORMAL to NORMAL transition) when Notification_Threshold records have
been added since the last one (Clause 13.3.7, 135.1 Clause 8.4.7).
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

from bacpypes3.basetypes import EventState, EventType, Reliability
from bacpypes3.local.trendlog import MAX_RECORD_NUMBER, TrendLogObjectIR
from bacpypes3.primitivedata import ObjectIdentifier

from .trendlog_support import (
    local_app,
    notification_class,
    settle,
    use_virtual_time,
)


@pytest.fixture(autouse=True)
async def clock(monkeypatch, clocked_test):
    use_virtual_time(monkeypatch)
    yield clocked_test


async def setup(**kwargs):
    app = local_app()
    app.add_object(notification_class())
    params = dict(
        objectIdentifier=("trend-log", 1),
        objectName="tl",
        enable=True,
        bufferSize=100,
        notificationThreshold=3,
        notificationClass=1,
    )
    params.update(kwargs)
    tl = TrendLogObjectIR(**params)
    app.add_object(tl)
    await settle()

    notifications: List[Dict[str, Any]] = []

    async def send_notifications(notification_parameters: Dict[str, Any]) -> None:
        notifications.append(notification_parameters)

    tl._event_algorithm.send_notifications = send_notifications  # type: ignore[method-assign]
    return app, tl, notifications


async def add_records(tl, count: int) -> None:
    for _ in range(count):
        tl.record(1.0)
    await settle()


async def test_buffer_ready(clock):
    app, tl, notifications = await setup()
    assert tl.eventState == EventState.normal

    await add_records(tl, 2)
    assert notifications == []
    assert tl.recordsSinceNotification == 2

    await add_records(tl, 1)
    assert len(notifications) == 1
    notification = notifications[0]
    assert notification["eventType"] == EventType.bufferReady
    assert notification["fromState"] == EventState.normal
    assert notification["toState"] == EventState.normal
    assert notification["priority"] == 30
    assert notification["notifyType"].attr == "event"

    buffer_ready = notification["eventValues"].bufferReady
    assert buffer_ready.previousNotification == 0
    assert buffer_ready.currentNotification == 3
    assert buffer_ready.bufferProperty.objectIdentifier == ObjectIdentifier(
        "trend-log,1"
    )
    assert buffer_ready.bufferProperty.propertyIdentifier.attr == "logBuffer"
    assert buffer_ready.bufferProperty.deviceIdentifier == ObjectIdentifier("device,1")

    assert tl.lastNotifyRecord == 3
    assert tl.recordsSinceNotification == 0
    assert tl.eventState == EventState.normal
    assert tl.eventTimeStamps[2].datetime is not None

    # the next one continues from the last one
    await add_records(tl, 3)
    assert len(notifications) == 2
    buffer_ready = notifications[1]["eventValues"].bufferReady
    assert buffer_ready.previousNotification == 3
    assert buffer_ready.currentNotification == 6
    assert tl.lastNotifyRecord == 6

    app.delete_object(tl)


async def test_buffer_ready_counts_status_records(clock):
    app, tl, notifications = await setup()
    tl.enable = False
    tl.enable = True
    await add_records(tl, 1)
    assert len(notifications) == 1
    assert notifications[0]["eventValues"].bufferReady.currentNotification == 3

    app.delete_object(tl)


async def test_purge_restarts_the_count(clock):
    app, tl, notifications = await setup()
    await add_records(tl, 2)
    tl.purge()
    await settle()
    assert tl.lastNotifyRecord == 3
    assert tl.recordsSinceNotification == 0

    await add_records(tl, 2)
    assert notifications == []
    await add_records(tl, 1)
    assert len(notifications) == 1
    buffer_ready = notifications[0]["eventValues"].bufferReady
    assert buffer_ready.previousNotification == 3
    assert buffer_ready.currentNotification == 6

    app.delete_object(tl)


async def test_buffer_ready_wraps(clock):
    app, tl, notifications = await setup(
        totalRecordCount=MAX_RECORD_NUMBER - 1, lastNotifyRecord=MAX_RECORD_NUMBER - 1
    )
    await add_records(tl, 3)
    assert len(notifications) == 1
    buffer_ready = notifications[0]["eventValues"].bufferReady
    assert buffer_ready.previousNotification == MAX_RECORD_NUMBER - 1
    assert buffer_ready.currentNotification == 2

    app.delete_object(tl)


async def test_to_normal_not_enabled(clock):
    app, tl, notifications = await setup(eventEnable=[1, 1, 0])
    await add_records(tl, 5)
    assert notifications == []
    assert tl.lastNotifyRecord == 0
    assert tl.recordsSinceNotification == 5

    app.delete_object(tl)


async def test_zero_threshold(clock):
    app, tl, notifications = await setup(notificationThreshold=0)
    await add_records(tl, 5)
    assert notifications == []

    app.delete_object(tl)


async def test_fault(clock):
    app, tl, notifications = await setup()
    tl.reliability = Reliability.communicationFailure
    await settle()
    assert tl.eventState == EventState.fault
    assert list(tl.statusFlags) == [1, 1, 0, 0]
    assert notifications[-1]["eventType"] == EventType.changeOfReliability

    # no buffer ready notifications while in fault
    await add_records(tl, 5)
    assert len(notifications) == 1

    tl.reliability = Reliability.noFaultDetected
    await settle()
    assert tl.eventState == EventState.normal

    # back to normal, the records since the last notification are reported
    assert notifications[1]["toState"] == EventState.normal
    assert notifications[-1]["eventType"] == EventType.bufferReady

    app.delete_object(tl)
