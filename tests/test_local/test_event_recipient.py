"""
Test Event Notification Recipients
----------------------------------

An event notification goes to the address of each recipient in the
Notification Class: a local or remote station, or a local or remote
broadcast (#25).
"""

from __future__ import annotations

import asyncio
from typing import List

from bacpypes3.apdu import APDU
from bacpypes3.app import Application
from bacpypes3.basetypes import Destination, EventState, Recipient, TimeStamp
from bacpypes3.local.analog import AnalogInputObjectIR
from bacpypes3.local.device import DeviceObject
from bacpypes3.object import NotificationClassObject
from bacpypes3.pdu import Address
from bacpypes3.primitivedata import Time


async def settle(n: int = 5) -> None:
    """Let the scheduled tasks and callbacks run."""
    for _ in range(n):
        await asyncio.sleep(0)


def destination(address, process_identifier: int) -> Destination:
    return Destination(
        validDays=[1] * 7,
        fromTime=Time("00:00:00"),
        toTime=Time("23:59:59.99"),
        recipient=Recipient(address=address),
        processIdentifier=process_identifier,
        issueConfirmedNotifications=False,
        transitions=[1, 1, 1],
    )


async def test_notification_destinations():
    recipients = [
        (b"\x14", Address("20")),
        ((0, b"\x15"), Address("21")),
        (Address("5:6.7.8.9"), Address("5:6.7.8.9")),
        (Address("5:*"), Address("5:*")),
        (Address("*"), Address("*")),
    ]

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
            recipientList=[
                destination(address, i) for i, (address, _) in enumerate(recipients)
            ],
        )
    )
    ai = AnalogInputObjectIR(
        objectIdentifier=("analog-input", 1),
        objectName="ai",
        presentValue=50.0,
        statusFlags=[0, 0, 0, 0],
        eventState=EventState.normal,
        outOfService=False,
        units="degreesFahrenheit",
        timeDelay=0,
        notificationClass=1,
        highLimit=100.0,
        lowLimit=0.0,
        deadband=1.0,
        limitEnable=[1, 1],
        eventEnable=[1, 1, 1],
        ackedTransitions=[1, 1, 1],
        notifyType="alarm",
        eventTimeStamps=[TimeStamp.as_time()] * 3,
        eventDetectionEnable=True,
    )
    app.add_object(ai)
    await settle()

    # capture the notifications instead of sending them
    requests: List[APDU] = []

    def request(apdu: APDU) -> asyncio.Future:
        requests.append(apdu)
        future = asyncio.get_running_loop().create_future()
        future.set_result(None)
        return future

    app.request = request  # type: ignore[method-assign]

    ai.presentValue = 150.0
    await settle()
    assert ai.eventState == EventState.highLimit

    destinations = {apdu.processIdentifier: apdu.pduDestination for apdu in requests}
    assert destinations == {i: pdu for i, (_, pdu) in enumerate(recipients)}

    app.close()
