#!/usr/bin/env python3

"""
A pending transition to or from FAULT survives other changes.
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


async def test_value_changes_during_time_delay() -> None:
    app = make_app()
    ai = analog_input(timeDelay=1)
    app.add_object(ai)
    await settle()
    transitions = capture(ai)

    # to FAULT, meanwhile the value goes over the high limit
    ai.reliability = Reliability.communicationFailure
    await settle()
    ai.presentValue = 120.0
    await asyncio.sleep(1.2)
    assert ai.eventState == EventState.fault
    assert transitions == [(EventState.normal, EventState.fault)]

    # back to NORMAL, meanwhile the value changes
    transitions.clear()
    ai.reliability = Reliability.noFaultDetected
    await settle()
    ai.presentValue = 50.0
    await asyncio.sleep(1.2)
    assert ai.eventState == EventState.normal
    assert transitions == [(EventState.fault, EventState.normal)]

    app.close()


async def test_fault_goes_away_during_time_delay_offnormal() -> None:
    """An object that is still over the high limit stays in HIGH_LIMIT."""
    app = make_app()
    ai = analog_input(timeDelay=1, presentValue=120.0, eventState=EventState.highLimit)
    app.add_object(ai)
    await settle()
    transitions = capture(ai)

    ai.reliability = Reliability.communicationFailure
    await settle()
    ai.reliability = Reliability.noFaultDetected
    await asyncio.sleep(1.2)
    assert ai.eventState == EventState.highLimit
    assert transitions == []

    app.close()


async def test_fault_goes_away_during_time_delay() -> None:
    app = make_app()
    ai = analog_input(timeDelay=1)
    app.add_object(ai)
    await settle()
    transitions = capture(ai)

    ai.reliability = Reliability.communicationFailure
    await settle()
    ai.reliability = Reliability.noFaultDetected
    await settle()
    ai.presentValue = 51.0
    await asyncio.sleep(1.2)
    assert ai.eventState == EventState.normal
    assert transitions == []

    app.close()
