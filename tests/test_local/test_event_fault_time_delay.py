#!/usr/bin/env python3

"""
Time_Delay and Time_Delay_Normal don't delay the transitions to and from FAULT.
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


async def test_fault_is_not_delayed() -> None:
    app = make_app()
    ai = analog_input(timeDelay=60, timeDelayNormal=60)
    app.add_object(ai)
    await settle()
    transitions = capture(ai)

    ai.reliability = Reliability.communicationFailure
    await settle()
    assert ai.eventState == EventState.fault

    # other changes don't matter in the meantime
    ai.presentValue = 52.0
    await settle()
    assert ai.eventState == EventState.fault

    ai.reliability = Reliability.noFaultDetected
    await settle()
    assert ai.eventState == EventState.normal
    assert transitions == [
        (EventState.normal, EventState.fault),
        (EventState.fault, EventState.normal),
    ]

    app.close()


async def test_event_algorithm_is_delayed_after_fault() -> None:
    """The time delay of a high value starts again when the fault is gone."""
    app = make_app()
    ai = analog_input(timeDelay=1)
    app.add_object(ai)
    await settle()
    transitions = capture(ai)

    ai.presentValue = 120.0
    await settle()
    ai.reliability = Reliability.communicationFailure
    await asyncio.sleep(1.2)
    assert ai.eventState == EventState.fault

    ai.reliability = Reliability.noFaultDetected
    await settle()
    assert ai.eventState == EventState.normal
    await asyncio.sleep(1.2)
    assert ai.eventState == EventState.highLimit
    assert transitions == [
        (EventState.normal, EventState.fault),
        (EventState.fault, EventState.normal),
        (EventState.normal, EventState.highLimit),
    ]

    app.close()


async def test_fault_that_is_gone_at_once() -> None:
    """An object that is still over the high limit stays in HIGH_LIMIT."""
    app = make_app()
    ai = analog_input(presentValue=120.0, eventState=EventState.highLimit)
    app.add_object(ai)
    await settle()
    transitions = capture(ai)

    # both changes come before the algorithm runs
    ai.reliability = Reliability.communicationFailure
    ai.reliability = Reliability.noFaultDetected
    await settle()
    assert ai.eventState == EventState.highLimit
    assert transitions == []

    app.close()
