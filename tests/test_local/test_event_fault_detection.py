#!/usr/bin/env python3

"""
A fault that is detected because the present value changed is reported.
"""

import asyncio
from typing import Any

from bacpypes3.app import Application
from bacpypes3.basetypes import EventState, Reliability
from bacpypes3.local.analog import AnalogInputObjectFD, AnalogInputObjectIR
from bacpypes3.local.device import DeviceObject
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


class AnalogInputObjectIRFD(AnalogInputObjectIR, AnalogInputObjectFD):
    """An analog input with intrinsic reporting and fault detection."""


def analog_input(**kwargs: Any) -> AnalogInputObjectIRFD:
    params = {
        "objectIdentifier": ("analog-input", 1),
        "objectName": "ai",
        "presentValue": 50.0,
        "units": "degreesFahrenheit",
        "statusFlags": [0, 0, 0, 0],
        "eventState": EventState.normal,
        "reliability": Reliability.noFaultDetected,
        "outOfService": False,
        "timeDelay": 0,
        "notificationClass": 1,
        "highLimit": 100.0,
        "lowLimit": 0.0,
        "deadband": 1.0,
        "limitEnable": [1, 1],
    }
    params.update(kwargs)
    return AnalogInputObjectIRFD(**params)


async def test_value_and_reliability_change_together() -> None:
    app = make_app()
    ai = analog_input(faultLowLimit=-50.0, faultHighLimit=150.0)
    app.add_object(ai)
    await settle()
    transitions = capture(ai)

    # outside of the fault limits, the change of the value schedules both
    # algorithms and the fault algorithm changes the reliability
    ai.presentValue = 200.0
    await settle()
    assert ai.reliability == Reliability.overRange
    assert ai.eventState == EventState.fault
    assert transitions == [(EventState.normal, EventState.fault)]

    # not a fault, but still over the high limit
    transitions.clear()
    ai.presentValue = 120.0
    await settle()
    assert ai.reliability == Reliability.noFaultDetected
    assert ai.eventState == EventState.highLimit
    assert transitions == [
        (EventState.fault, EventState.normal),
        (EventState.normal, EventState.highLimit),
    ]

    app.close()


async def test_value_and_inhibit_change_together() -> None:
    app = make_app()
    ai = analog_input(eventAlgorithmInhibit=False)
    app.add_object(ai)
    await settle()

    ai.presentValue = 120.0
    await settle()
    assert ai.eventState == EventState.highLimit

    # still over the high limit, inhibiting goes back to normal
    ai.presentValue = 130.0
    ai.eventAlgorithmInhibit = True
    await settle()
    assert ai.eventState == EventState.normal

    app.close()
