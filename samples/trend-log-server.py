"""
Trend Log Server
================

A device with an Analog Value object whose present value ramps up and down,
and two Trend Log objects that record it, keeping the records in memory
(the default ListLogBuffer store):

- trend-log,1 polls the value every --interval seconds and has BUFFER_READY
  intrinsic reporting, a notification is sent to the --recipient address
  (if there is one) every --threshold records.
- trend-log,2 records the value when it changes by at least the COV
  increment of the analog value.

Read the logs with ReadRange, for example with read-range-console.py:

    python trend-log-server.py --address 127.0.0.1/24 --instance 1000
    python read-range-console.py --address 127.0.0.2/24 --instance 1001
    > read_range 127.0.0.1 trend-log,1 log-buffer p 1 - - 10
    > read_range 127.0.0.1 trend-log,2 log-buffer t - 2026-12-14 09:00:00 5

See trend-log-sqlite.py for the same device keeping the records in an
SQLite database so they survive a restart.
"""

from __future__ import annotations

import asyncio
from typing import Optional

from bacpypes3.app import Application
from bacpypes3.argparse import SimpleArgumentParser
from bacpypes3.basetypes import (
    DeviceAddress,
    Destination,
    DeviceObjectPropertyReference,
    EventState,
    LoggingType,
    Recipient,
)
from bacpypes3.debugging import ModuleLogger
from bacpypes3.local.analog import AnalogValueObject
from bacpypes3.local.trendlog import TrendLogObject, TrendLogObjectIR
from bacpypes3.object import NotificationClassObject
from bacpypes3.pdu import Address
from bacpypes3.primitivedata import Time

# some debugging
_debug = 0
_log = ModuleLogger(globals())


def notification_class(recipient: Optional[str]) -> NotificationClassObject:
    """Send confirmed BUFFER_READY notifications to the recipient address."""
    recipient_list = []
    if recipient:
        address = Address(recipient)
        recipient_list.append(
            Destination(
                validDays=[1, 1, 1, 1, 1, 1, 1],
                fromTime=Time((0, 0, 0, 0)),
                toTime=Time((23, 59, 59, 99)),
                recipient=Recipient(
                    address=DeviceAddress(networkNumber=0, macAddress=address.addrAddr)
                ),
                processIdentifier=1,
                issueConfirmedNotifications=True,
                transitions=[1, 1, 1],
            )
        )
    return NotificationClassObject(
        objectIdentifier=("notification-class", 1),
        objectName="NC1",
        notificationClass=1,
        priority=[10, 20, 30],
        ackRequired=[0, 0, 0],
        recipientList=recipient_list,
    )


async def ramp(av: AnalogValueObject, low: float, high: float) -> None:
    """Ramp the present value up a degree a second, then back down."""
    value, step = low, 1.0
    while True:
        av.presentValue = value
        await asyncio.sleep(1.0)
        if not (low <= value + step <= high):
            step = -step
        value += step


async def main() -> None:
    app = None
    try:
        parser = SimpleArgumentParser()
        parser.add_argument(
            "--interval", type=float, default=10.0, help="polling interval, seconds"
        )
        parser.add_argument(
            "--buffer-size", type=int, default=1000, help="records in each log"
        )
        parser.add_argument(
            "--threshold", type=int, default=10, help="records per BUFFER_READY"
        )
        parser.add_argument(
            "--recipient", type=str, default=None, help="address for notifications"
        )
        args = parser.parse_args()
        if _debug:
            _log.debug("args: %r", args)

        # build an application
        app = Application.from_args(args)
        if _debug:
            _log.debug("app: %r", app)

        av = AnalogValueObject(
            objectIdentifier=("analog-value", 1),
            objectName="Ramp",
            presentValue=70.0,
            statusFlags=[0, 0, 0, 0],
            eventState=EventState.normal,
            outOfService=False,
            units="degreesFahrenheit",
            covIncrement=2.0,
        )
        app.add_object(av)
        app.add_object(notification_class(args.recipient))

        source = DeviceObjectPropertyReference(
            objectIdentifier=av.objectIdentifier, propertyIdentifier="present-value"
        )

        # polled, with BUFFER_READY notifications
        app.add_object(
            TrendLogObjectIR(
                objectIdentifier=("trend-log", 1),
                objectName="Ramp Polled",
                enable=True,
                bufferSize=args.buffer_size,
                logDeviceObjectProperty=source,
                loggingType=LoggingType.polled,
                logInterval=int(args.interval * 100),
                notificationThreshold=args.threshold,
                notificationClass=1,
            )
        )

        # change of value
        app.add_object(
            TrendLogObject(
                objectIdentifier=("trend-log", 2),
                objectName="Ramp COV",
                enable=True,
                bufferSize=args.buffer_size,
                logDeviceObjectProperty=source,
                loggingType=LoggingType.cov,
            )
        )

        print(f"device: {app.device_object.objectIdentifier}")
        print(f"trend-log,1 polls analog-value,1 every {args.interval}s")
        print("trend-log,2 logs analog-value,1 changes of 2.0 or more")

        await ramp(av, 70.0, 80.0)

    except (KeyboardInterrupt, asyncio.CancelledError):
        if _debug:
            _log.debug("keyboard interrupt")
    finally:
        if app:
            app.close()


if __name__ == "__main__":
    asyncio.run(main())
