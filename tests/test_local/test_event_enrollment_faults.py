#!/usr/bin/env python3

"""
The faults of an Event Enrollment object, its own and of the monitored object.
"""

import asyncio
from typing import Any

from bacpypes3.app import Application
from bacpypes3.basetypes import (
    DeviceObjectPropertyReference,
    EventParameter,
    EventParameterOutOfRange,
    EventState,
    FaultParameter,
    FaultParameterOutOfRange,
    FaultParameterOutOfRangeValue,
    Reliability,
    TimeStamp,
)
from bacpypes3.local.analog import AnalogValueObject
from bacpypes3.local.device import DeviceObject
from bacpypes3.local.event import EventEnrollmentObject
from bacpypes3.object import NotificationClassObject


async def settle(n: int = 20) -> None:
    """Let the scheduled tasks and callbacks run."""
    for _ in range(n):
        await asyncio.sleep(0)


def make_app() -> Application:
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
            recipientList=[],
        )
    )
    return app


def capture(obj: Any) -> list[tuple[EventState, EventState]]:
    """Collect the from-state and to-state of the notifications."""
    transitions: list[tuple[EventState, EventState]] = []

    async def send_notifications(params: Any) -> None:
        transitions.append((params["fromState"], params["toState"]))

    obj._event_algorithm.send_notifications = send_notifications
    return transitions


def event_enrollment(**kwargs: Any) -> EventEnrollmentObject:
    return EventEnrollmentObject(
        objectIdentifier=("event-enrollment", 1),
        objectName="ee",
        eventType="outOfRange",
        notifyType="alarm",
        eventParameters=EventParameter(
            outOfRange=EventParameterOutOfRange(
                timeDelay=0, lowLimit=0.0, highLimit=100.0, deadband=1.0
            )
        ),
        objectPropertyReference=DeviceObjectPropertyReference(
            objectIdentifier=("analog-value", 1),
            propertyIdentifier="present-value",
        ),
        eventState=EventState.normal,
        eventEnable=[1, 1, 1],
        ackedTransitions=[1, 1, 1],
        notificationClass=1,
        eventTimeStamps=[TimeStamp.as_time()] * 3,
        eventDetectionEnable=True,
        statusFlags=[0, 0, 0, 0],
        **kwargs,
    )


def analog_value(**kwargs: Any) -> AnalogValueObject:
    return AnalogValueObject(
        objectIdentifier=("analog-value", 1),
        objectName="av",
        presentValue=50.0,
        units="degreesFahrenheit",
        statusFlags=[0, 0, 0, 0],
        eventState=EventState.normal,
        outOfService=False,
        **kwargs,
    )


async def test_fault_out_of_range() -> None:
    app = make_app()
    av = analog_value()
    ee = event_enrollment(
        faultType="faultOutOfRange",
        faultParameters=FaultParameter(
            faultOutOfRange=FaultParameterOutOfRange(
                minNormalValue=FaultParameterOutOfRangeValue(real=-50.0),
                maxNormalValue=FaultParameterOutOfRangeValue(real=150.0),
            )
        ),
    )
    app.add_object(av)
    app.add_object(ee)
    await settle()
    transitions = capture(ee)
    assert ee.reliability == Reliability.noFaultDetected

    av.presentValue = 200.0
    await settle()
    assert ee.reliability == Reliability.overRange
    assert ee.eventState == EventState.fault
    assert transitions == [(EventState.normal, EventState.fault)]

    # still a fault, nothing to report
    transitions.clear()
    av.presentValue = 201.0
    await settle()
    assert ee.reliability == Reliability.overRange
    assert ee.eventState == EventState.fault
    assert transitions == []

    # not a fault, but still over the high limit
    av.presentValue = 120.0
    await settle()
    assert ee.reliability == Reliability.noFaultDetected
    assert ee.eventState == EventState.highLimit

    app.close()


async def test_monitored_object_fault() -> None:
    app = make_app()
    av = analog_value(reliability=Reliability.noFaultDetected)
    ee = event_enrollment()
    app.add_object(av)
    app.add_object(ee)
    await settle()
    transitions = capture(ee)

    av.reliability = Reliability.communicationFailure
    await settle()
    assert ee.reliability == Reliability.monitoredObjectFault
    assert ee.eventState == EventState.fault
    assert transitions == [(EventState.normal, EventState.fault)]

    transitions.clear()
    av.reliability = Reliability.noFaultDetected
    await settle()
    assert ee.reliability == Reliability.noFaultDetected
    assert ee.eventState == EventState.normal
    assert transitions == [(EventState.fault, EventState.normal)]

    app.delete_object(ee)
    assert not av._property_monitors["reliability"]

    app.close()


async def test_monitored_object_without_reliability() -> None:
    app = make_app()
    av = analog_value()
    ee = event_enrollment()
    assert ee.reliability == Reliability.noFaultDetected
    app.add_object(av)
    app.add_object(ee)
    await settle()
    assert ee.reliability == Reliability.noFaultDetected

    av.presentValue = 120.0
    await settle()
    assert ee.eventState == EventState.highLimit

    app.close()
