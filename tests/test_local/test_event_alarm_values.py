#!/usr/bin/env python3

"""
The alarm values can be changed while the application is running.
"""

import asyncio
from typing import Any

from bacpypes3.app import Application
from bacpypes3.basetypes import BinaryPV, EventState
from bacpypes3.local.binary import BinaryInputObjectIR
from bacpypes3.local.device import DeviceObject
from bacpypes3.local.event import (
    ChangeOfStateEventAlgorithm,
    intrinsic_reporting_defaults,
)
from bacpypes3.local.multistate import MultiStateInputObject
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


class MultiStateInputObjectIR(MultiStateInputObject):
    """A multi-state input with intrinsic reporting."""

    def __init__(self, **kwargs: Any) -> None:
        intrinsic_reporting_defaults(kwargs)
        super().__init__(**kwargs)
        self._event_algorithm = ChangeOfStateEventAlgorithm(None, self)


async def test_alarm_value_change() -> None:
    app = make_app()
    bi = BinaryInputObjectIR(
        objectIdentifier=("binary-input", 1),
        objectName="bi",
        presentValue="inactive",
        polarity="normal",
        statusFlags=[0, 0, 0, 0],
        eventState=EventState.normal,
        outOfService=False,
        timeDelay=0,
        notificationClass=1,
        alarmValue="active",
    )
    app.add_object(bi)
    await settle()
    transitions = capture(bi)

    # the present value is the new alarm value
    await bi.write_property("alarmValue", BinaryPV.inactive)
    await settle()
    assert bi.eventState == EventState.offnormal
    assert transitions == [(EventState.normal, EventState.offnormal)]

    # the previous alarm value is normal
    transitions.clear()
    bi.presentValue = "active"
    await settle()
    assert bi.eventState == EventState.normal
    assert transitions == [(EventState.offnormal, EventState.normal)]

    app.close()


async def test_alarm_values_change() -> None:
    app = make_app()
    msi = MultiStateInputObjectIR(
        objectIdentifier=("multi-state-input", 1),
        objectName="msi",
        presentValue=2,
        numberOfStates=3,
        statusFlags=[0, 0, 0, 0],
        eventState=EventState.normal,
        outOfService=False,
        timeDelay=0,
        notificationClass=1,
        alarmValues=[3],
    )
    app.add_object(msi)
    await settle()
    capture(msi)

    await msi.write_property("alarmValues", [2, 3])
    await settle()
    assert msi.eventState == EventState.offnormal

    await msi.write_property("alarmValues", [])
    await settle()
    assert msi.eventState == EventState.normal

    app.close()
