#!/usr/bin/env python3

"""
A different reason for a fault is reported.
"""

import asyncio
from typing import Any

from bacpypes3.app import Application
from bacpypes3.basetypes import EventState, Reliability
from bacpypes3.local.analog import AnalogInputObjectIR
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


def analog_input(**kwargs: Any) -> AnalogInputObjectIR:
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
    return AnalogInputObjectIR(**params)


async def test_fault_to_fault() -> None:
    app = make_app()
    ai = analog_input()
    app.add_object(ai)
    await settle()
    transitions = capture(ai)

    ai.reliability = Reliability.communicationFailure
    await settle()
    assert ai.eventState == EventState.fault
    assert transitions == [(EventState.normal, EventState.fault)]

    # a different fault is another TO-FAULT transition
    transitions.clear()
    ai.reliability = Reliability.noSensor
    await settle()
    assert ai.eventState == EventState.fault
    assert transitions == [(EventState.fault, EventState.fault)]

    # something else that changes isn't
    transitions.clear()
    ai.presentValue = 120.0
    await settle()
    assert ai.eventState == EventState.fault
    assert transitions == []

    ai.reliability = Reliability.noFaultDetected
    await settle()
    assert ai.eventState == EventState.highLimit

    app.close()
