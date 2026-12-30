from __future__ import annotations

import pytest

from bacpypes3.basetypes import (
    CalendarEntry,
    DailySchedule,
    DateRange,
    SpecialEvent,
    SpecialEventPeriod,
    TimeValue,
)
from bacpypes3.local.schedule import ScheduleObject
from bacpypes3.primitivedata import Date, Null, Real, Time


def _make_schedule(**kwargs) -> ScheduleObject:
    kwargs.setdefault(
        "weeklySchedule", [DailySchedule(daySchedule=[]) for _ in range(7)]
    )
    kwargs.setdefault(
        "effectivePeriod",
        DateRange(
            startDate=Date("2026-01-01"),
            endDate=Date("2026-12-31"),
        ),
    )
    sched = ScheduleObject(
        objectIdentifier="schedule,1",
        objectName="sched",
        presentValue=Real(0.0),
        scheduleDefault=Real(10.0),
        **kwargs,
    )
    if sched._interpret_schedule_handle:
        sched._interpret_schedule_handle.cancel()
    return sched


async def test_weekly_schedule_null_falls_back_to_schedule_default():
    # 2026-01-05 is a Monday (day-of-week == 1)
    monday = DailySchedule(
        daySchedule=[
            TimeValue(time=Time("08:00:00.00"), value=Real(22.0)),
            TimeValue(time=Time("17:00:00.00"), value=Null(())),
        ]
    )
    weekly = [monday] + [DailySchedule(daySchedule=[]) for _ in range(6)]
    sched = _make_schedule(weeklySchedule=weekly)

    val_day, _ = sched.eval(Date("2026-01-05"), Time("12:00:00.00"))
    assert val_day == Real(22.0)

    val_after_null, _ = sched.eval(Date("2026-01-05"), Time("18:00:00.00"))
    assert val_after_null.get_value() == Real(10.0)


async def test_exception_schedule_null_relinquishes_to_lower_priority():
    period = SpecialEventPeriod(calendarEntry=CalendarEntry(date=Date("2026-01-05")))
    high_prio = SpecialEvent(
        period=period,
        listOfTimeValues=[
            TimeValue(time=Time("09:00:00.00"), value=Real(99.0)),
            TimeValue(time=Time("11:00:00.00"), value=Null(())),
        ],
        eventPriority=1,
    )
    low_prio = SpecialEvent(
        period=period,
        listOfTimeValues=[
            TimeValue(time=Time("08:00:00.00"), value=Real(55.0)),
        ],
        eventPriority=2,
    )
    sched = _make_schedule(exceptionSchedule=[high_prio, low_prio])

    val_high, _ = sched.eval(Date("2026-01-05"), Time("10:00:00.00"))
    assert val_high == Real(99.0)

    val_relinquished, _ = sched.eval(Date("2026-01-05"), Time("12:00:00.00"))
    assert val_relinquished == Real(55.0)


async def test_exception_schedule_same_priority_lowest_index_wins():
    period = SpecialEventPeriod(
        calendarEntry=CalendarEntry(date=Date("2026-01-05"))
    )
    first = SpecialEvent(
        period=period,
        listOfTimeValues=[
            TimeValue(time=Time("09:00:00.00"), value=Real(99.0)),
            TimeValue(time=Time("11:00:00.00"), value=Null(())),
        ],
        eventPriority=5,
    )
    second = SpecialEvent(
        period=period,
        listOfTimeValues=[
            TimeValue(time=Time("08:00:00.00"), value=Real(55.0)),
            TimeValue(time=Time("10:30:00.00"), value=Null(())),
            TimeValue(time=Time("12:00:00.00"), value=Real(66.0)),
        ],
        eventPriority=5,
    )
    sched = _make_schedule(exceptionSchedule=[first, second])

    # only the second one has a value, the first one is the next transition
    value, transition = sched.eval(Date("2026-01-05"), Time("08:30:00.00"))
    assert value == Real(55.0)
    assert transition == Time("09:00:00.00")

    # both have a value
    value, _ = sched.eval(Date("2026-01-05"), Time("10:00:00.00"))
    assert value == Real(99.0)

    # the NULL in the second one relinquishes only its own value
    value, _ = sched.eval(Date("2026-01-05"), Time("10:45:00.00"))
    assert value == Real(99.0)

    # the first one has been relinquished
    value, _ = sched.eval(Date("2026-01-05"), Time("12:30:00.00"))
    assert value == Real(66.0)


async def test_interpret_schedule_outside_effective_period_does_not_raise():
    sched = _make_schedule(
        effectivePeriod=DateRange(
            startDate=Date("2099-01-01"),
            endDate=Date("2099-12-31"),
        )
    )
    # Should not raise TypeError when eval() returns None
    sched.interpret_schedule()
    assert sched.presentValue.get_value() == Real(0.0)


@pytest.mark.parametrize("edate", ["1999-06-15", "2026-01-05", "2099-12-31"])
async def test_missing_effective_period_is_always(edate):
    monday = DailySchedule(
        daySchedule=[TimeValue(time=Time("08:00:00.00"), value=Real(22.0))]
    )
    sched = _make_schedule(
        effectivePeriod=None,
        weeklySchedule=[monday] * 7,
    )
    assert sched.effectivePeriod is None

    # every date is in effect, the schedule default before the first value
    val_early, _ = sched.eval(Date(edate), Time("07:00:00.00"))
    assert val_early.get_value() == Real(10.0)
    val_day, _ = sched.eval(Date(edate), Time("12:00:00.00"))
    assert val_day == Real(22.0)

    # interpreting it doesn't raise and changes the present value
    sched.interpret_schedule()
    assert sched.presentValue.get_value() != Real(0.0)
    if sched._interpret_schedule_handle:
        sched._interpret_schedule_handle.cancel()


@pytest.mark.parametrize("bad_priority", [0, 17])
async def test_exception_schedule_invalid_priority_raises_value_error(bad_priority):
    event = SpecialEvent(
        period=SpecialEventPeriod(calendarEntry=CalendarEntry(date=Date("2026-01-05"))),
        listOfTimeValues=[TimeValue(time=Time("09:00:00.00"), value=Real(55.0))],
        eventPriority=bad_priority,
    )
    sched = _make_schedule(exceptionSchedule=[event])
    with pytest.raises(ValueError, match="eventPriority out of range"):
        sched.eval(Date("2026-01-05"), Time("10:00:00.00"))
