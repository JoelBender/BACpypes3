"""
Test Event Notification Valid Days
----------------------------------

An event notification goes to a Notification Class destination only on the
days of the week in its Valid_Days.  The check always used Thursday's bit,
whatever the day.
"""

from __future__ import annotations

import asyncio
from typing import List, Optional

import pytest

from bacpypes3.apdu import APDU
from bacpypes3.app import Application
from bacpypes3.basetypes import (
    DaysOfWeek,
    Destination,
    DeviceAddress,
    EventState,
    Recipient,
    TimeStamp,
)
from bacpypes3.local import event as event_module
from bacpypes3.local.analog import AnalogInputObjectIR
from bacpypes3.local.device import DeviceObject
from bacpypes3.object import NotificationClassObject
from bacpypes3.primitivedata import Date, Time

# Monday 2026-12-14 through Sunday 2026-12-20
WEEK = [(126, 12, 14 + day, day + 1) for day in range(7)]
DAY_NAMES = [
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
]


async def settle(n: int = 5) -> None:
    """Let the scheduled tasks and callbacks run."""
    for _ in range(n):
        await asyncio.sleep(0)


def destination(valid_days: List[int], process_identifier: int) -> Destination:
    return Destination(
        validDays=valid_days,
        fromTime=Time("00:00:00"),
        toTime=Time("23:59:59.99"),
        recipient=Recipient(address=DeviceAddress(networkNumber=0, macAddress=b"\x14")),
        processIdentifier=process_identifier,
        issueConfirmedNotifications=False,
        transitions=[1, 1, 1],
    )


@pytest.mark.parametrize("day", range(7), ids=DAY_NAMES)
async def test_valid_days(monkeypatch, day):
    today = WEEK[day]

    class FixedDate(Date):
        @classmethod
        def now(cls, when: Optional[float] = None) -> Date:
            return cls(today)

    monkeypatch.setattr(event_module, "Date", FixedDate)

    only_today = [0] * 7
    only_today[day] = 1
    all_but_today = [1 - bit for bit in only_today]

    app = Application()
    app.add_object(
        DeviceObject(
            objectIdentifier=("device", 1),
            objectName="dev",
            vendorIdentifier=999,
        )
    )
    app.add_object(
        NotificationClassObject(
            objectIdentifier=("notification-class", 1),
            objectName="nc",
            notificationClass=1,
            priority=[10, 20, 30],
            ackRequired=[0, 0, 0],
            recipientList=[
                destination(only_today, 1),
                destination(all_but_today, 2),
                destination([1] * 7, 3),
            ],
        )
    )
    ai = AnalogInputObjectIR(
        objectIdentifier=("analog-input", 1),
        objectName="ai",
        presentValue=50.0,
        statusFlags=[0, 0, 0, 0],
        eventState=EventState.normal,
        outOfService=False,
        units="degreesFahrenheit",
        timeDelay=0,
        notificationClass=1,
        highLimit=100.0,
        lowLimit=0.0,
        deadband=1.0,
        limitEnable=[1, 1],
        eventEnable=[1, 1, 1],
        ackedTransitions=[1, 1, 1],
        notifyType="alarm",
        eventTimeStamps=[TimeStamp.as_time()] * 3,
        eventDetectionEnable=True,
    )
    app.add_object(ai)
    await settle()

    # capture the notifications instead of sending them
    requests: List[APDU] = []

    def request(apdu: APDU) -> asyncio.Future:
        requests.append(apdu)
        future = asyncio.get_running_loop().create_future()
        future.set_result(None)
        return future

    app.request = request  # type: ignore[method-assign]

    ai.presentValue = 150.0
    await settle()
    assert ai.eventState == EventState.highLimit

    assert sorted(apdu.processIdentifier for apdu in requests) == [1, 3]

    app.close()


def test_week_matches_days_of_week():
    """The days used above are the ones Date.now() gives for that week."""
    for day, today in enumerate(WEEK):
        assert Date(today).is_valid
        assert getattr(DaysOfWeek, DAY_NAMES[day]) == day
