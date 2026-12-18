"""
Trend Log test support
----------------------

Helpers shared by the trend log tests: a time source that follows the virtual
clock of ClockedTest, applications with and without a network, and functions
to look at the records in the buffer.
"""

from __future__ import annotations

import asyncio
import itertools
import time
from typing import Any, Dict, List, Optional

from bacpypes3.app import Application
from bacpypes3.basetypes import (
    DeviceObjectPropertyReference,
    EventState,
    LogRecord,
    TimeStamp,
)
from bacpypes3.local.analog import AnalogValueObject
from bacpypes3.local.device import DeviceObject
from bacpypes3.local.logbuffer import ListLogBuffer, SQLiteLogBuffer
from bacpypes3.local.trendlog import TrendLogObject
from bacpypes3.object import NotificationClassObject
from bacpypes3.pdu import Address
from bacpypes3.vlan import VirtualNetwork

# 08:00:00 local time on a Monday, the virtual clock starts at zero
BASE_TIME = time.mktime((2026, 1, 5, 8, 0, 0, 0, 0, -1))

# names for the stores the tests run against
STORES = ["list", "sqlite"]


def make_store(kind: str):
    if kind == "list":
        return ListLogBuffer()
    if kind == "sqlite":
        return SQLiteLogBuffer(":memory:")
    raise ValueError(kind)


def use_virtual_time(monkeypatch) -> None:
    """Make the trend logs use the event loop (virtual) clock."""
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(
        TrendLogObject, "_time", staticmethod(lambda: BASE_TIME + loop.time())
    )


async def settle(n: int = 10) -> None:
    """Let the scheduled tasks and callbacks run."""
    for _ in range(n):
        await asyncio.sleep(0)


def local_app(instance: int = 1) -> Application:
    """An application without a network, enough for local sources."""
    app = Application()
    app.add_object(
        DeviceObject(
            objectIdentifier=("device", instance),
            objectName=f"dev-{instance}",
            vendorIdentifier=999,
        )
    )
    return app


def analog_value(instance: int = 1, value: float = 0.0, **kwargs) -> AnalogValueObject:
    return AnalogValueObject(
        objectIdentifier=("analog-value", instance),
        objectName=f"av-{instance}",
        presentValue=value,
        statusFlags=[0, 0, 0, 0],
        eventState=EventState.normal,
        outOfService=False,
        units="degreesFahrenheit",
        **kwargs,
    )


def notification_class(instance: int = 1) -> NotificationClassObject:
    return NotificationClassObject(
        objectIdentifier=("notification-class", instance),
        objectName=f"nc-{instance}",
        notificationClass=instance,
        # to-offnormal, to-fault, to-normal
        priority=[10, 20, 30],
        ackRequired=[0, 0, 0],
        recipientList=[],
    )


def source(
    object_identifier="analog-value,1",
    property_identifier="present-value",
    device_identifier=None,
    array_index: Optional[int] = None,
) -> DeviceObjectPropertyReference:
    return DeviceObjectPropertyReference(
        objectIdentifier=object_identifier,
        propertyIdentifier=property_identifier,
        propertyArrayIndex=array_index,
        deviceIdentifier=device_identifier,
    )


def describe(record: LogRecord) -> Any:
    """A short form of a record that is easy to compare."""
    datum = record.logDatum
    choice = datum._choice
    if choice == "logStatus":
        status = datum.logStatus
        flags = [
            name
            for name, bit in zip(
                ("disabled", "purged", "interrupted"), list(status) + [0, 0, 0]
            )
            if bit
        ]
        return ("status",) + tuple(flags)
    if choice == "failure":
        return ("failure", datum.failure.errorCode.attr)
    value = getattr(datum, choice)
    if choice == "realValue":
        return float(value)
    if choice in ("unsignedValue", "integerValue", "enumeratedValue"):
        return (choice, int(value))
    if choice == "booleanValue":
        return bool(value)
    return (choice, value)


def describe_all(trend_log: TrendLogObject) -> List[Any]:
    return [describe(record) for record in trend_log.log_buffer]


def seconds(record: LogRecord) -> float:
    """The timestamp of a record, in seconds of the virtual clock."""
    year, month, day, _ = record.timestamp.date
    hour, minute, second, hundredth = record.timestamp.time
    return (
        time.mktime((year + 1900, month, day, hour, minute, second, 0, 0, -1))
        + hundredth / 100.0
        - BASE_TIME
    )


def data_records(trend_log: TrendLogObject) -> List[LogRecord]:
    return [r for r in trend_log.log_buffer if r.logDatum.logStatus is None]


def unspecified_timestamps() -> List[TimeStamp]:
    return [TimeStamp.as_time()] * 3


#
#   Two devices on a virtual network
#

_network_counter = itertools.count(1)


def _device(instance: int) -> Dict[str, Any]:
    return {
        "object-identifier": f"device,{instance}",
        "object-name": f"Device-{instance}",
        "object-type": "device",
        "application-software-version": "1.0",
        "firmware-revision": "N/A",
        "max-apdu-length-accepted": 1024,
        "model-name": "N/A",
        "number-of-apdu-retries": 0,
        "apdu-timeout": 3000,
        "protocol-revision": 31,
        "protocol-version": 1,
        "segmentation-supported": "segmented-both",
        "system-status": "operational",
        "vendor-identifier": 999,
        "vendor-name": "BACpypes",
    }


def _port(network_name: str, mac_address: str) -> Dict[str, Any]:
    return {
        "object-identifier": "network-port,1",
        "object-name": "NetworkPort-1",
        "object-type": "network-port",
        "changes-pending": False,
        "mac-address": mac_address,
        "network-interface-name": network_name,
        "network-type": "virtual",
        "out-of-service": False,
        "protocol-level": "bacnet-application",
        "reliability": "no-fault-detected",
    }


class Network:
    """
    A virtual network with a logging device (instance 10, address 0x0a) and
    a source device (instance 20, address 0x14).
    """

    def __init__(self) -> None:
        self.name = f"trend-log-test-{next(_network_counter)}"
        VirtualNetwork(self.name)
        self.logger = Application.from_json([_device(10), _port(self.name, "0x0a")])
        self.source = Application.from_json([_device(20), _port(self.name, "0x14")])
        self.source_address = Address("0x14")

    def close(self) -> None:
        self.logger.close()
        self.source.close()
        VirtualNetwork._networks.pop(self.name, None)
