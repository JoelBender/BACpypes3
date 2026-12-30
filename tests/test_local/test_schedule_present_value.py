"""
Test the Initial Present Value of a Local Schedule Object
---------------------------------------------------------

A configuration does not usually have the present value of a schedule, the
schedule computes it, but it must have the datatype of the schedule.  It is
taken from the schedule default, or when that is Null the first value of the
weekly schedule or the exception schedule.
"""

import pytest

from bacpypes3.app import Application
from bacpypes3.basetypes import (
    BinaryPV,
    CalendarEntry,
    DailySchedule,
    SpecialEvent,
    SpecialEventPeriod,
    TimeValue,
)
from bacpypes3.json import sequence_to_json
from bacpypes3.local.device import DeviceObject
from bacpypes3.local.schedule import ScheduleObject
from bacpypes3.object import ScheduleObject as StandardScheduleObject
from bacpypes3.primitivedata import Date, Null, ObjectIdentifier, Real, Time


def _weekly(value):
    return [
        DailySchedule(daySchedule=[TimeValue(time=Time("08:00:00"), value=value)])
    ] * 7


def test_from_schedule_default():
    schedule = ScheduleObject(objectIdentifier="schedule,1", scheduleDefault=Real(65.0))
    assert schedule.presentValue.get_value() == Real(65.0)


def test_from_weekly_schedule():
    schedule = ScheduleObject(
        objectIdentifier="schedule,1",
        scheduleDefault=Null(()),
        weeklySchedule=_weekly(BinaryPV("active")),
    )
    value = schedule.presentValue.get_value()
    assert value == BinaryPV("active")


def test_from_exception_schedule():
    special_event = SpecialEvent(
        period=SpecialEventPeriod(calendarEntry=CalendarEntry(date=Date("2026-12-25"))),
        listOfTimeValues=[TimeValue(time=Time("00:00:00"), value=Real(55.0))],
        eventPriority=1,
    )
    schedule = ScheduleObject(
        objectIdentifier="schedule,1",
        weeklySchedule=_weekly(Null(())),
        exceptionSchedule=[special_event],
    )
    assert schedule.presentValue.get_value() == Real(55.0)


def test_given_present_value_is_kept():
    schedule = ScheduleObject(
        objectIdentifier="schedule,1",
        presentValue=Real(1.0),
        scheduleDefault=Real(65.0),
    )
    assert schedule.presentValue.get_value() == Real(1.0)


def test_only_null_values():
    schedule = ScheduleObject(
        objectIdentifier="schedule,1",
        scheduleDefault=Null(()),
        weeklySchedule=_weekly(Null(())),
    )
    assert isinstance(schedule.presentValue.get_value(), Null)


def test_no_values():
    with pytest.raises(RuntimeError, match="presentValue required"):
        ScheduleObject(objectIdentifier="schedule,1")


async def test_from_json_without_present_value():
    """The schedule default is a tag list in JSON."""
    schedule = StandardScheduleObject(
        objectIdentifier="schedule,1",
        objectName="Schedule-1",
        scheduleDefault=Real(65.0),
        weeklySchedule=_weekly(Real(72.0)),
    )
    schedule_json = sequence_to_json(schedule)
    assert "present-value" not in schedule_json

    device = DeviceObject(
        objectIdentifier="device,15", objectName="Device-15", vendorIdentifier=999
    )
    app = Application.from_json([sequence_to_json(device), schedule_json])
    try:
        new_schedule = app.get_object_id(ObjectIdentifier("schedule,1"))
        assert type(new_schedule) is ScheduleObject
        assert isinstance(new_schedule.presentValue.get_value(), Real)
    finally:
        app.close()
