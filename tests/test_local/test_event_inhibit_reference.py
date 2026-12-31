#!/usr/bin/env python3

"""
Event_Algorithm_Inhibit follows the Event_Algorithm_Inhibit_Ref.
"""

import asyncio
from typing import Any

from bacpypes3.app import Application
from bacpypes3.basetypes import EventState, ObjectPropertyReference, Reliability
from bacpypes3.local.analog import AnalogInputObjectIR
from bacpypes3.local.binary import BinaryValueObject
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


def binary_value(present_value: str) -> BinaryValueObject:
    return BinaryValueObject(
        objectIdentifier=("binary-value", 1),
        objectName="inhibit",
        presentValue=present_value,
        statusFlags=[0, 0, 0, 0],
        eventState=EventState.normal,
        outOfService=False,
    )


async def test_inhibit_reference() -> None:
    app = make_app()
    ai = analog_input(
        eventAlgorithmInhibit=False,
        eventAlgorithmInhibitRef=ObjectPropertyReference(
            objectIdentifier=("binary-value", 1),
            propertyIdentifier="present-value",
        ),
    )

    # the referenced object can be added after the one that refers to it
    bv = binary_value("active")
    app.add_object(ai)
    app.add_object(bv)
    await settle()
    capture(ai)

    # starts with the value of the referenced property
    assert ai.eventAlgorithmInhibit
    ai.presentValue = 120.0
    await settle()
    assert ai.eventState == EventState.normal

    bv.presentValue = "inactive"
    await settle()
    assert not ai.eventAlgorithmInhibit
    assert ai.eventState == EventState.highLimit

    bv.presentValue = "active"
    await settle()
    assert ai.eventAlgorithmInhibit
    assert ai.eventState == EventState.normal

    # a deleted object doesn't follow it any longer
    app.delete_object(ai)
    assert not bv._property_monitors["presentValue"]

    app.close()
