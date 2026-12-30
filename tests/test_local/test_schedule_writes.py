from __future__ import annotations

import asyncio
import gc
from datetime import datetime, timedelta
from typing import Any

import pytest

from bacpypes3.basetypes import (
    CalendarEntry,
    DailySchedule,
    DateRange,
    DeviceObjectPropertyReference,
    SpecialEvent,
    SpecialEventPeriod,
    TimeValue,
)
from bacpypes3.debugging import ModuleLogger
from bacpypes3.local.analog import AnalogValueObjectCmd
from bacpypes3.local.schedule import ScheduleObject
from bacpypes3.primitivedata import Date, Null, ObjectIdentifier, Real, Time

_debug = 0
_log = ModuleLogger(globals())


class StubApplication:
    device_object = None

    def __init__(self, *objs: Any) -> None:
        self.objects = {obj.objectIdentifier: obj for obj in objs}

    def get_object_id(self, objid: ObjectIdentifier) -> Any:
        return self.objects.get(objid)


def schedule_object(**kwargs: Any) -> ScheduleObject:
    kwargs.setdefault("scheduleDefault", Real(0.0))
    kwargs.setdefault(
        "weeklySchedule", [DailySchedule(daySchedule=[]) for _ in range(7)]
    )
    sched = ScheduleObject(
        objectIdentifier="schedule,1",
        objectName="sched",
        presentValue=Real(0.0),
        effectivePeriod=DateRange(
            startDate=Date("2000-01-01"), endDate=Date("2099-12-31")
        ),
        **kwargs,
    )
    if sched._interpret_schedule_handle:
        sched._interpret_schedule_handle.cancel()
    return sched


async def test_present_value_written_to_reference():
    target = AnalogValueObjectCmd(
        objectIdentifier="analog-value,1",
        objectName="av",
        presentValue=1.0,
    )
    sched = schedule_object(
        listOfObjectPropertyReferences=[
            DeviceObjectPropertyReference(
                objectIdentifier="analog-value,1",
                propertyIdentifier="present-value",
            )
        ],
        priorityForWriting=8,
    )
    sched._app = StubApplication(sched, target)

    sched.presentValue = Real(42.0)
    for _ in range(3):
        await asyncio.sleep(0)

    assert target.presentValue == 42.0
    assert target.priorityArray[7].real == 42.0


async def test_write_error_is_retrieved():
    target = AnalogValueObjectCmd(
        objectIdentifier="analog-value,1",
        objectName="av",
        presentValue=1.0,
    )
    sched = schedule_object(
        listOfObjectPropertyReferences=[
            DeviceObjectPropertyReference(
                objectIdentifier="analog-value,1",
                propertyIdentifier="priority-array",
            )
        ],
        priorityForWriting=8,
    )
    sched._app = StubApplication(sched, target)

    loop = asyncio.get_running_loop()
    unhandled: list[dict[str, Any]] = []
    loop.set_exception_handler(lambda loop, context: unhandled.append(context))
    try:
        sched.presentValue = Real(42.0)
        for _ in range(3):
            await asyncio.sleep(0)
        gc.collect()
    finally:
        loop.set_exception_handler(None)

    assert unhandled == []
    assert target.presentValue == 1.0


class ClockedDevice:
    """Provides the local date and time following the clock of the test."""

    vendorIdentifier = 999

    def __init__(self, clocked_test: Any, start: str) -> None:
        self.clocked_test = clocked_test
        self.start = datetime.fromisoformat(start)

    @property
    def now(self) -> datetime:
        return self.start + timedelta(seconds=self.clocked_test.time)

    @property
    def localDate(self) -> Date:
        return Date(self.now.date())

    @property
    def localTime(self) -> Time:
        return Time(self.now.time())


async def test_schedule_starts_with_effective_period(clocked_test):
    sched = schedule_object(scheduleDefault=Real(5.0))
    sched.effectivePeriod = DateRange(
        startDate=Date("2026-03-03"), endDate=Date("2026-03-03")
    )
    sched._app = StubApplication(sched)
    sched._app.device_object = ClockedDevice(clocked_test, "2026-03-01T12:00:00")

    sched.interpret_schedule()
    await clocked_test(35 * 3600)
    assert sched.presentValue.get_value() == 0.0

    # the third of March starts
    await clocked_test(2 * 3600)
    assert sched.presentValue.get_value() == 5.0

    sched._interpret_schedule_handle.cancel()


async def test_configuration_changes_are_interpreted_once(clocked_test, monkeypatch):
    sched = schedule_object()
    sched._app = StubApplication(sched)
    sched._app.device_object = ClockedDevice(clocked_test, "2026-03-01T12:00:00")

    sched.interpret_schedule()
    sched.scheduleDefault = Real(5.0)
    assert sched.presentValue.get_value() == 5.0

    sched.effectivePeriod = DateRange(
        startDate=Date("2026-03-02"), endDate=Date("2026-03-31")
    )
    sched.scheduleDefault = Real(6.0)
    assert sched.presentValue.get_value() == 5.0

    sched.effectivePeriod = DateRange(
        startDate=Date("2026-03-01"), endDate=Date("2026-03-31")
    )
    assert sched.presentValue.get_value() == 6.0

    # there is one interpretation a day, no matter how many changes there were
    evaluated = []
    monkeypatch.setattr(
        ScheduleObject, "eval", lambda self, edate, etime: evaluated.append(edate)
    )
    await clocked_test(24 * 3600)
    assert evaluated == [Date("2026-03-02")]

    sched._interpret_schedule_handle.cancel()


def counting_target() -> tuple[AnalogValueObjectCmd, list[tuple[Any, Any]]]:
    """A target object and the (value, priority) pairs written to it."""
    written: list[tuple[Any, Any]] = []

    class CountingValue(AnalogValueObjectCmd):
        async def write_property(self, attr, value, index=None, priority=None):
            written.append((value, priority))
            await super().write_property(attr, value, index, priority)

    target = CountingValue(
        objectIdentifier="analog-value,1",
        objectName="av",
        presentValue=1.0,
    )
    return target, written


def referencing_schedule(**kwargs: Any) -> ScheduleObject:
    return schedule_object(
        listOfObjectPropertyReferences=[
            DeviceObjectPropertyReference(
                objectIdentifier="analog-value,1",
                propertyIdentifier="present-value",
            )
        ],
        priorityForWriting=8,
        **kwargs,
    )


async def test_entering_effective_period_writes_unchanged_value(clocked_test):
    """Upon entering its effective period the schedule writes its value to
    the references, also when Present_Value doesn't change (Clause 12.24.4)."""
    target, written = counting_target()
    sched = referencing_schedule(scheduleDefault=Real(5.0))
    sched.presentValue = Real(5.0)
    sched.effectivePeriod = DateRange(
        startDate=Date("2026-03-03"), endDate=Date("2026-03-04")
    )
    sched._app = StubApplication(sched, target)
    sched._app.device_object = ClockedDevice(clocked_test, "2026-03-01T12:00:00")

    sched.interpret_schedule()
    await clocked_test(35 * 3600)
    assert written == []

    # the third of March starts
    await clocked_test(2 * 3600)
    assert sched.presentValue.get_value() == 5.0
    assert written == [(5.0, 8)]
    assert target.priorityArray[7].real == 5.0

    # the next day it is still in effect with the same value, no write
    await clocked_test(24 * 3600)
    assert written == [(5.0, 8)]

    sched._interpret_schedule_handle.cancel()


async def test_first_interpretation_writes_unchanged_value(clocked_test):
    """A schedule that is in effect when it is first interpreted writes its
    value, even the one it was created with."""
    target, written = counting_target()
    sched = referencing_schedule(scheduleDefault=Real(0.0))
    sched._app = StubApplication(sched, target)
    sched._app.device_object = ClockedDevice(clocked_test, "2026-03-01T12:00:00")

    sched.interpret_schedule()
    await clocked_test(0)
    assert written == [(0.0, 8)]
    assert target.presentValue == 0.0

    # interpreted again while in effect, nothing changed, no write
    sched.interpret_schedule()
    await clocked_test(0)
    assert written == [(0.0, 8)]

    # deleted and added again, it enters its effective period again
    sched._pre_delete()
    sched.interpret_schedule()
    await clocked_test(0)
    assert written == [(0.0, 8), (0.0, 8)]

    sched._interpret_schedule_handle.cancel()


async def test_effective_period_written_into_effect(clocked_test):
    """Writing an Effective_Period that includes today enters it."""
    target, written = counting_target()
    sched = referencing_schedule(scheduleDefault=Real(5.0))
    sched.presentValue = Real(5.0)
    sched.effectivePeriod = DateRange(
        startDate=Date("2026-04-01"), endDate=Date("2026-04-30")
    )
    sched._app = StubApplication(sched, target)
    sched._app.device_object = ClockedDevice(clocked_test, "2026-03-01T12:00:00")

    sched.interpret_schedule()
    await clocked_test(0)
    assert written == []

    sched.effectivePeriod = DateRange(
        startDate=Date("2026-03-01"), endDate=Date("2026-03-31")
    )
    await clocked_test(0)
    assert written == [(5.0, 8)]

    # leaving and entering again writes again
    sched.effectivePeriod = DateRange(
        startDate=Date("2026-04-01"), endDate=Date("2026-04-30")
    )
    sched.effectivePeriod = DateRange(
        startDate=Date("2026-03-01"), endDate=Date("2026-03-31")
    )
    await clocked_test(0)
    assert written == [(5.0, 8), (5.0, 8)]

    sched._interpret_schedule_handle.cancel()


async def test_entering_with_a_new_value_writes_once(clocked_test):
    """Entering with a different value writes it once, through the change
    of Present_Value."""
    target, written = counting_target()
    sched = referencing_schedule(scheduleDefault=Real(7.0))
    sched._app = StubApplication(sched, target)
    sched._app.device_object = ClockedDevice(clocked_test, "2026-03-01T12:00:00")

    sched.interpret_schedule()
    await clocked_test(0)
    assert sched.presentValue.get_value() == 7.0
    assert written == [(7.0, 8)]

    sched._interpret_schedule_handle.cancel()


#
#   Write_Every_Scheduled_Action, Clause 12.24.25
#

HOUR = 3600


def every_day(*pairs: tuple[str, Any]) -> list[DailySchedule]:
    return [
        DailySchedule(daySchedule=[TimeValue(time=Time(t), value=v) for t, v in pairs])
        for _ in range(7)
    ]


def started_schedule(clocked_test, start: str, **kwargs: Any):
    """A schedule writing to a target, interpreted at the start time."""
    target, written = counting_target()
    sched = referencing_schedule(**kwargs)
    sched._app = StubApplication(sched, target)
    sched._app.device_object = ClockedDevice(clocked_test, start)
    sched.interpret_schedule()
    return sched, written


@pytest.mark.parametrize("write_every", [True, False])
async def test_pair_with_the_same_value(clocked_test, write_every):
    """A time-value pair with the value already in effect is written only
    with Write_Every_Scheduled_Action."""
    sched, written = started_schedule(
        clocked_test,
        "2026-03-02T06:00:00",
        scheduleDefault=Real(0.0),
        weeklySchedule=every_day(("08:00:00", Real(5.0)), ("12:00:00", Real(5.0))),
        writeEveryScheduledAction=write_every,
    )
    await clocked_test(0)
    assert written == [(0.0, 8)]

    # 08:00 changes the value, 12:00 doesn't
    await clocked_test(3 * HOUR)
    assert written == [(0.0, 8), (5.0, 8)]
    await clocked_test(4 * HOUR)
    if write_every:
        assert written == [(0.0, 8), (5.0, 8), (5.0, 8)]
    else:
        assert written == [(0.0, 8), (5.0, 8)]

    sched._interpret_schedule_handle.cancel()


@pytest.mark.parametrize("write_every", [True, False])
async def test_schedule_default_each_day(clocked_test, write_every):
    """The Schedule_Default comes into effect at the start of each day."""
    sched, written = started_schedule(
        clocked_test,
        "2026-03-02T12:00:00",
        scheduleDefault=Real(0.0),
        writeEveryScheduledAction=write_every,
    )
    await clocked_test(0)
    assert written == [(0.0, 8)]

    await clocked_test(2 * 24 * HOUR)
    assert written == [(0.0, 8)] * (3 if write_every else 1)

    sched._interpret_schedule_handle.cancel()


async def test_relinquished_to_the_same_default(clocked_test):
    """A Null time-value pair brings back the Schedule_Default, written even
    though it is the value already in effect."""
    sched, written = started_schedule(
        clocked_test,
        "2026-03-02T09:00:00",
        scheduleDefault=Real(5.0),
        weeklySchedule=every_day(("08:00:00", Real(5.0)), ("12:00:00", Null(()))),
        writeEveryScheduledAction=True,
    )
    await clocked_test(0)
    assert written == [(5.0, 8)]

    await clocked_test(4 * HOUR)
    assert written == [(5.0, 8), (5.0, 8)]

    sched._interpret_schedule_handle.cancel()


async def test_exception_with_the_same_value(clocked_test):
    """A special event's time-value pair coming into effect is a scheduled
    action too."""
    sched, written = started_schedule(
        clocked_test,
        "2026-03-02T09:00:00",
        scheduleDefault=Real(0.0),
        weeklySchedule=every_day(("08:00:00", Real(5.0))),
        exceptionSchedule=[
            SpecialEvent(
                period=SpecialEventPeriod(
                    calendarEntry=CalendarEntry(date=Date("2026-03-02"))
                ),
                listOfTimeValues=[TimeValue(time=Time("10:00:00"), value=Real(5.0))],
                eventPriority=8,
            )
        ],
        writeEveryScheduledAction=True,
    )
    await clocked_test(0)
    assert written == [(5.0, 8)]

    await clocked_test(2 * HOUR)
    assert written == [(5.0, 8), (5.0, 8)]

    sched._interpret_schedule_handle.cancel()


async def test_unrelated_change_not_written(clocked_test):
    """Interpreted again with the same time-value pair in effect, nothing new
    comes into effect."""
    sched, written = started_schedule(
        clocked_test,
        "2026-03-02T09:00:00",
        scheduleDefault=Real(0.0),
        weeklySchedule=every_day(("08:00:00", Real(5.0))),
        writeEveryScheduledAction=True,
    )
    await clocked_test(0)
    assert written == [(5.0, 8)]

    # a special event on another day
    sched.exceptionSchedule = [
        SpecialEvent(
            period=SpecialEventPeriod(
                calendarEntry=CalendarEntry(date=Date("2026-03-10"))
            ),
            listOfTimeValues=[TimeValue(time=Time("10:00:00"), value=Real(7.0))],
            eventPriority=8,
        )
    ]
    await clocked_test(0)
    assert written == [(5.0, 8)]

    sched._interpret_schedule_handle.cancel()


async def test_entering_with_an_unchanged_pair(clocked_test):
    """Entering the effective period while a time-value pair is in effect,
    with the value Present_Value already has, writes it (Clause 12.24.4).
    The pair's value is a Real and Present_Value an AnyAtomic, they are
    compared like setting Present_Value compares them."""
    target, written = counting_target()
    sched = referencing_schedule(
        scheduleDefault=Real(0.0),
        weeklySchedule=every_day(("08:00:00", Real(5.0))),
    )
    sched.presentValue = Real(5.0)
    sched._app = StubApplication(sched, target)
    sched._app.device_object = ClockedDevice(clocked_test, "2026-03-02T09:00:00")

    sched.interpret_schedule()
    await clocked_test(0)
    assert written == [(5.0, 8)]

    sched._interpret_schedule_handle.cancel()
