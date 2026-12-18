"""
Test Trend Log conformance, ANSI/ASHRAE 135.1
---------------------------------------------

The Trend Log object tests of Clause 7.3.2.24 and the BUFFER_READY tests of
Clause 8.4.7, following the test steps with a testing device (TD) and the
implementation under test (IUT) on a virtual network.  The TD reads and
writes the IUT properties with ReadProperty, WriteProperty, and ReadRange,
acts as the COV server for the remote source tests, and is the recipient of
event notifications.

7.3.2.24.11 (Notify_Time, protocol revisions 1 and 2) and 7.3.2.24.14
(Time_Change) are not supported.

Where the 135.1-2009 text does not count the log-status records that later
revisions require (7.3.2.24.13), like the record added when Log_Enable is
written FALSE in 7.3.2.24.10, the check uses the values in the notification.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, List, Tuple

import pytest

from bacpypes3.apdu import (
    ConfirmedEventNotificationRequest,
    ReadPropertyMultipleRequest,
    ReadRangeACK,
    ReadRangeRequest,
    SimpleAckPDU,
)
from bacpypes3.basetypes import (
    DateTime,
    DeviceAddress,
    Destination,
    EventState,
    EventType,
    LoggingType,
    LogRecord,
    Range,
    RangeByPosition,
    RangeByTime,
    Recipient,
)
from bacpypes3.constructeddata import ListOf
from bacpypes3.local.trendlog import TrendLogObject, TrendLogObjectIR
from bacpypes3.object import NotificationClassObject
from bacpypes3.pdu import Address
from bacpypes3.primitivedata import Date, ObjectIdentifier, Time

from .trendlog_support import (
    BASE_TIME,
    Network,
    analog_value,
    describe,
    seconds,
    settle,
    source,
    use_virtual_time,
)

IUT = Address("0x0a")
TL = ObjectIdentifier("trend-log,1")
AV = ObjectIdentifier("analog-value,1")

# the fail times of the test, seconds
INTERNAL_PROCESSING_FAIL_TIME = 1
NOTIFICATION_FAIL_TIME = 1
RESUBSCRIPTION_INTERVAL_TOLERANCE = 1


@pytest.fixture
async def clock(monkeypatch, clocked_test):
    use_virtual_time(monkeypatch)
    yield clocked_test


@pytest.fixture
async def network(clock):
    network = Network()
    try:
        yield network
    finally:
        for app in (network.logger, network.source):
            for obj in list(app.objectIdentifier.values()):
                if isinstance(obj, TrendLogObject):
                    app.delete_object(obj)
        network.close()


def at(offset: float) -> DateTime:
    return DateTime(datetime.fromtimestamp(BASE_TIME + offset))


def iut_trend_log(network: Network, cls=TrendLogObject, **kwargs) -> TrendLogObject:
    """A trend log in the IUT logging a local analog value every second."""
    if AV not in network.logger.objectIdentifier:
        network.logger.add_object(analog_value(value=1.0, covIncrement=1.0))
    params = dict(
        objectIdentifier=TL,
        objectName="tl",
        enable=False,
        stopWhenFull=False,
        bufferSize=100,
        logDeviceObjectProperty=source(),
        loggingType=LoggingType.polled,
        logInterval=100,
    )
    params.update(kwargs)
    tl = cls(**params)
    network.logger.add_object(tl)
    return tl


def notifications_to_td(network: Network) -> None:
    """A notification class in the IUT that sends confirmed notifications to the TD."""
    network.logger.add_object(
        NotificationClassObject(
            objectIdentifier=("notification-class", 1),
            objectName="nc",
            notificationClass=1,
            priority=[10, 20, 30],
            ackRequired=[0, 0, 0],
            recipientList=[
                Destination(
                    validDays=[1, 1, 1, 1, 1, 1, 1],
                    fromTime=Time((0, 0, 0, 0)),
                    toTime=Time((23, 59, 59, 99)),
                    recipient=Recipient(
                        address=DeviceAddress(networkNumber=0, macAddress=b"\x14")
                    ),
                    processIdentifier=7,
                    issueConfirmedNotifications=True,
                    transitions=[1, 1, 1],
                )
            ],
        )
    )


def receive_notifications(network: Network, clock) -> List[Tuple[float, Any]]:
    """The TD receives and acknowledges event notifications."""
    received: List[Tuple[float, Any]] = []

    async def do_ConfirmedEventNotificationRequest(apdu):
        received.append((clock.time, apdu))
        await network.source.response(SimpleAckPDU(context=apdu))

    network.source.do_ConfirmedEventNotificationRequest = (
        do_ConfirmedEventNotificationRequest
    )
    return received


class TD:
    """The testing device side of the steps."""

    def __init__(self, network: Network, clock) -> None:
        self.app = network.source
        self.clock = clock

    async def read(self, prop: str, objid=TL) -> Any:
        value = await self.app.read_property(IUT, objid, prop)
        await settle()
        return value

    async def write(self, prop: str, value: Any, objid=TL) -> None:
        response = await self.app.write_property(IUT, objid, prop, value)
        assert response is None, response
        await settle()

    async def wait(self, seconds: float) -> None:
        await self.clock(seconds)

    async def wait_while(
        self, condition: Callable[[], Any], step: float = 1, limit: int = 1000
    ) -> None:
        """WHILE (condition) DO {}"""
        for _ in range(limit):
            if not await condition():
                return
            await self.clock(step)
        raise AssertionError("condition never changed")

    async def read_range(self, range_: Range) -> Tuple[ReadRangeACK, List[LogRecord]]:
        request = ReadRangeRequest(
            objectIdentifier=TL, propertyIdentifier="log-buffer", range=range_
        )
        request.pduDestination = IUT
        ack = await self.app.request(request)
        assert isinstance(ack, ReadRangeACK), ack
        return ack, list(ack.itemData.cast_out(ListOf(LogRecord)))


def by_position(index: int, count: int) -> Range:
    return Range(byPosition=RangeByPosition(referenceIndex=index, count=count))


def is_status(record: LogRecord, **bits: bool) -> bool:
    status = record.logDatum.logStatus
    if status is None:
        return False
    names = ("logDisabled", "bufferPurged", "logInterrupted")
    flags = dict(zip(names, list(status) + [0, 0, 0]))
    return all(bool(flags[name]) == value for name, value in bits.items())


#
#   7.3.2.24.1 Log_Enable Test
#


@pytest.mark.parametrize("mode", ["polled", "cov"])
async def test_7_3_2_24_1_log_enable(network, clock, mode):
    if mode == "polled":
        iut_trend_log(network, logInterval=500)
    else:
        iut_trend_log(network, logInterval=0, loggingType=LoggingType.cov)
    await settle()
    td = TD(network, clock)

    async def make_change():
        value = await td.read("present-value", AV)
        await td.write("present-value", value + 5.0, AV)

    i = await td.read("log-interval")
    await td.write("enable", False)
    await td.write("record-count", 0)
    await td.wait(INTERNAL_PROCESSING_FAIL_TIME)
    await td.write("enable", True)
    x = await td.read("total-record-count")
    if i == 0:
        await make_change()
    else:
        await td.wait(i / 100)
    await td.wait(NOTIFICATION_FAIL_TIME + INTERNAL_PROCESSING_FAIL_TIME)
    assert await td.read("total-record-count") > x

    await td.write("enable", False)
    y = await td.read("total-record-count")
    if i == 0:
        await make_change()
    else:
        await td.wait(i / 100)
    await td.wait(NOTIFICATION_FAIL_TIME + INTERNAL_PROCESSING_FAIL_TIME)
    assert await td.read("total-record-count") == y


#
#   7.3.2.24.2 Start_Time Test
#


async def test_7_3_2_24_2_start_time(network, clock):
    iut_trend_log(network, enable=True, logInterval=500, startTime=at(100))
    await settle()
    td = TD(network, clock)

    await td.write("record-count", 0)
    await td.wait(INTERNAL_PROCESSING_FAIL_TIME)
    x = await td.read("total-record-count")
    await td.wait(5)
    await td.wait(NOTIFICATION_FAIL_TIME + INTERNAL_PROCESSING_FAIL_TIME)
    assert await td.read("total-record-count") == x

    async def before_start():
        if clock.time >= 100:
            return False
        assert await td.read("total-record-count") == x
        return True

    await td.wait_while(before_start)
    await td.wait(NOTIFICATION_FAIL_TIME + INTERNAL_PROCESSING_FAIL_TIME)
    await td.wait(5)
    await td.wait(NOTIFICATION_FAIL_TIME + INTERNAL_PROCESSING_FAIL_TIME)
    assert await td.read("total-record-count") > x


#
#   7.3.2.24.3 Stop_Time Test
#


async def test_7_3_2_24_3_stop_time(network, clock):
    iut_trend_log(network, logInterval=500, stopTime=at(100))
    await settle()
    td = TD(network, clock)

    await td.write("enable", False)
    await td.wait(INTERNAL_PROCESSING_FAIL_TIME)
    await td.write("record-count", 0)
    await td.write("enable", True)
    x = await td.read("record-count")
    await td.wait(INTERNAL_PROCESSING_FAIL_TIME)
    await td.wait(5)
    await td.wait(NOTIFICATION_FAIL_TIME + INTERNAL_PROCESSING_FAIL_TIME)
    assert await td.read("total-record-count") > x

    async def before_stop():
        return clock.time < 100

    await td.wait_while(before_stop)
    await td.wait(NOTIFICATION_FAIL_TIME + INTERNAL_PROCESSING_FAIL_TIME)
    x = await td.read("total-record-count")
    await td.wait(5)
    await td.wait(NOTIFICATION_FAIL_TIME + INTERNAL_PROCESSING_FAIL_TIME)
    assert await td.read("total-record-count") == x


#
#   7.3.2.24.4 Log_Interval Test
#


async def test_7_3_2_24_4_log_interval(network, clock):
    tl = iut_trend_log(network, enable=True)
    await settle()
    td = TD(network, clock)

    for log_interval in (500, 200):
        await td.write("log-interval", log_interval)
        await td.write("record-count", 0)
        await td.wait(INTERNAL_PROCESSING_FAIL_TIME + 10 * log_interval / 100)

        times = [seconds(r) for r in tl.log_buffer if r.logDatum.logStatus is None]
        assert len(times) >= 9
        average = (times[-1] - times[0]) / (len(times) - 1)
        assert average == pytest.approx(log_interval / 100)


#
#   7.3.2.24.5 COV_Resubscription_Interval Test
#


async def test_7_3_2_24_5_cov_resubscription_interval(network, clock):
    network.source.add_object(analog_value(value=1.0, covIncrement=1.0))
    requests: List[Tuple[float, Any]] = []
    original = network.source.do_SubscribeCOVRequest

    async def do_SubscribeCOVRequest(apdu):
        requests.append((clock.time, apdu))
        await original(apdu)

    network.source.do_SubscribeCOVRequest = do_SubscribeCOVRequest

    interval = 60
    iut_trend_log(
        network,
        enable=True,
        loggingType=LoggingType.cov,
        logInterval=0,
        covResubscriptionInterval=interval,
        logDeviceObjectProperty=source(device_identifier="device,20"),
    )
    await settle()
    await clock(3 * interval + 1)

    # step 1, 5, and 10
    assert len(requests) == 4
    first = requests[0][1]
    for when, apdu in requests:
        assert apdu.monitoredObjectIdentifier == AV
        assert apdu.issueConfirmedNotifications
        assert apdu.lifetime >= interval
        assert apdu.subscriberProcessIdentifier == first.subscriberProcessIdentifier
        assert apdu.lifetime == first.lifetime

    # each one before the lesser of the interval plus the tolerance and the
    # lifetime, and not too soon
    for (t1, _), (t2, _) in zip(requests, requests[1:]):
        assert t2 - t1 <= min(
            interval + RESUBSCRIPTION_INTERVAL_TOLERANCE, first.lifetime
        )
        assert t2 - t1 >= interval - RESUBSCRIPTION_INTERVAL_TOLERANCE


#
#   7.3.2.24.6 Stop_When_Full Tests
#


@pytest.mark.parametrize("stop_when_full", [True, False])
async def test_7_3_2_24_6_stop_when_full(network, clock, stop_when_full):
    iut_trend_log(network, bufferSize=10, stopWhenFull=stop_when_full)
    await settle()
    td = TD(network, clock)
    buffer_size = await td.read("buffer-size")

    await td.write("record-count", 0)
    await td.wait(INTERNAL_PROCESSING_FAIL_TIME)
    x = await td.read("total-record-count")
    await td.write("enable", True)

    limit = buffer_size if stop_when_full else buffer_size + 1

    async def collecting():
        total = await td.read("total-record-count")
        return (total - x) % (2**32) < limit

    await td.wait_while(collecting, limit=100)
    await td.wait(INTERNAL_PROCESSING_FAIL_TIME)
    assert bool(await td.read("enable")) is (not stop_when_full)


#
#   7.3.2.24.7 Buffer_Size Test
#


async def test_7_3_2_24_7_buffer_size(network, clock):
    iut_trend_log(network, enable=True, bufferSize=10)
    await settle()
    td = TD(network, clock)

    async def not_full():
        return await td.read("record-count") < await td.read("buffer-size")

    await td.wait_while(not_full)
    await td.write("enable", False)
    await td.wait(INTERNAL_PROCESSING_FAIL_TIME)

    ack, records = await td.read_range(by_position(1, 100))
    assert len(records) == 10
    assert len({describe(r) for r in records} | {seconds(r) for r in records}) > 1


#
#   7.3.2.24.8 Record_Count Test
#


async def test_7_3_2_24_8_record_count(network, clock):
    iut_trend_log(network, bufferSize=10)
    await settle()
    td = TD(network, clock)

    await td.write("record-count", 0)
    await td.wait(INTERNAL_PROCESSING_FAIL_TIME)

    # the buffer has the buffer-purged record, no data
    ack, records = await td.read_range(by_position(1, 100))
    assert all(r.logDatum.logStatus is not None for r in records)

    for target in (5, 10):
        await td.write("enable", True)

        async def below_target():
            return await td.read("record-count") < target

        await td.wait_while(below_target)
        await td.write("enable", False)
        await td.wait(INTERNAL_PROCESSING_FAIL_TIME)
        ack, records = await td.read_range(by_position(1, 100))
        assert len(records) == await td.read("record-count")


#
#   7.3.2.24.9 Total_Record_Count Test
#


async def test_7_3_2_24_9_total_record_count(network, clock):
    iut_trend_log(network, bufferSize=10)
    await settle()
    td = TD(network, clock)

    await td.write("record-count", 0)
    await td.wait(INTERNAL_PROCESSING_FAIL_TIME)
    x = await td.read("total-record-count")
    y = await td.read("record-count")
    await td.write("enable", True)

    async def collecting():
        return await td.read("record-count") <= y + 1

    await td.wait_while(collecting)
    await td.write("enable", False)
    await td.wait(INTERNAL_PROCESSING_FAIL_TIME)

    total = await td.read("total-record-count")
    count = await td.read("record-count")
    assert total - x == count - y


#
#   7.3.2.24.10 Notification_Threshold Test, 7.3.2.24.X5 Last_Notify_Record
#   Test, 8.4.7 BUFFER_READY Tests
#


def check_buffer_ready(apdu, previous: int) -> int:
    """Check the parameters of a BUFFER_READY notification from the IUT."""
    assert isinstance(apdu, ConfirmedEventNotificationRequest)
    assert apdu.processIdentifier == 7
    assert apdu.initiatingDeviceIdentifier == ObjectIdentifier("device,10")
    assert apdu.eventObjectIdentifier == TL
    assert apdu.notificationClass == 1
    assert apdu.priority == 30
    assert apdu.eventType == EventType.bufferReady
    assert apdu.fromState == EventState.normal
    assert apdu.toState == EventState.normal

    buffer_ready = apdu.eventValues.bufferReady
    assert buffer_ready.bufferProperty.objectIdentifier == TL
    assert buffer_ready.bufferProperty.propertyIdentifier.attr == "logBuffer"
    assert buffer_ready.bufferProperty.deviceIdentifier == ObjectIdentifier("device,10")
    assert buffer_ready.previousNotification == previous
    return int(buffer_ready.currentNotification)


async def iut_trend_log_ir(network: Network, clock, threshold: int = 5):
    notifications_to_td(network)
    received = receive_notifications(network, clock)
    tl = iut_trend_log(
        network,
        cls=TrendLogObjectIR,
        notificationThreshold=threshold,
        notificationClass=1,
    )
    await settle()
    return tl, received


async def wait_for_notification(td: TD, received: list, count: int) -> Any:
    async def waiting():
        return len(received) < count

    await td.wait_while(waiting, step=0.5)
    return received[count - 1][1]


async def test_7_3_2_24_10_notification_threshold(network, clock):
    tl, received = await iut_trend_log_ir(network, clock)
    td = TD(network, clock)
    threshold = await td.read("notification-threshold")

    await td.write("record-count", 0)
    await td.wait(INTERNAL_PROCESSING_FAIL_TIME)
    x = await td.read("total-record-count")
    previous = await td.read("last-notify-record")
    await td.write("enable", True)

    apdu = await wait_for_notification(td, received, 1)
    current = check_buffer_ready(apdu, previous)
    await td.write("enable", False)
    assert current - x == threshold

    await td.write("enable", True)
    apdu = await wait_for_notification(td, received, 2)
    current = check_buffer_ready(apdu, current)
    await td.write("enable", False)
    assert current - x == 2 * threshold


async def test_7_3_2_24_x5_last_notify_record(network, clock):
    tl, received = await iut_trend_log_ir(network, clock)
    td = TD(network, clock)

    await td.write("record-count", 0)
    prev = await td.read("last-notify-record")
    await td.write("enable", True)
    apdu = await wait_for_notification(td, received, 1)
    c1 = check_buffer_ready(apdu, prev)
    await td.write("enable", False)
    assert await td.read("last-notify-record") == c1


async def test_7_3_2_24_17_records_since_notification(network, clock):
    tl, received = await iut_trend_log_ir(network, clock, threshold=10)
    td = TD(network, clock)

    await td.write("enable", True)
    await td.write("record-count", 0)
    apdu = await wait_for_notification(td, received, 1)
    c1 = int(apdu.eventValues.bufferReady.currentNotification)

    # collect fewer than Notification_Threshold - 1 records
    await td.wait(3)
    await td.write("enable", False)
    t1 = await td.read("total-record-count")
    assert 0 < t1 - c1 < 10 - 1
    assert await td.read("records-since-notification") == t1 - c1


async def test_8_4_7_buffer_ready(network, clock):
    tl, received = await iut_trend_log_ir(network, clock)
    td = TD(network, clock)

    assert await td.read("event-state") == EventState.normal
    previous = await td.read("last-notify-record")
    await td.write("enable", True)

    apdu = await wait_for_notification(td, received, 1)
    current = check_buffer_ready(apdu, previous)
    assert apdu.timestamp.datetime is not None

    apdu = await wait_for_notification(td, received, 2)
    check_buffer_ready(apdu, current)
    assert tl.eventTimeStamps[2].datetime is not None


#
#   7.3.2.24.12 COV Subscription Failure Test
#


async def test_7_3_2_24_12_cov_subscription_failure(network, clock):
    network.source.add_object(analog_value(value=1.0, covIncrement=1.0))
    requests: List[Any] = []

    async def do_SubscribeCOVRequest(apdu):
        # acknowledge, but never send a notification
        requests.append(apdu)
        await network.source.response(SimpleAckPDU(context=apdu))

    network.source.do_SubscribeCOVRequest = do_SubscribeCOVRequest

    interval = 60
    iut_trend_log(
        network,
        loggingType=LoggingType.cov,
        logInterval=0,
        covResubscriptionInterval=interval,
        logDeviceObjectProperty=source(device_identifier="device,20"),
    )
    await settle()
    td = TD(network, clock)

    assert await td.read("event-state") == EventState.normal
    await td.write("enable", True)
    await settle()
    assert len(requests) == 1
    assert requests[0].lifetime == 2 * interval

    await td.wait(interval)
    assert await td.read("event-state") == EventState.fault


#
#   7.3.2.24.13 Log-Status Test
#


async def test_7_3_2_24_13_log_status(network, clock):
    iut_trend_log(network, enable=True, logInterval=500)
    await settle()
    td = TD(network, clock)

    await td.write("enable", False)
    await td.write("record-count", 0)
    assert await td.read("record-count") == 1

    ack, records = await td.read_range(by_position(1, 1))
    assert list(ack.resultFlags) == [1, 1, 0]
    assert ack.itemCount == 1
    assert is_status(records[0], bufferPurged=True)

    await td.write("enable", True)
    await td.write("enable", False)

    ack, records = await td.read_range(by_position(1, 2))
    assert list(ack.resultFlags) == [1, 0, 0]
    assert ack.itemCount == 2
    assert is_status(records[0], bufferPurged=True)
    assert is_status(records[1], logDisabled=False, bufferPurged=False)

    ack, records = await td.read_range(
        Range(
            byTime=RangeByTime(
                referenceTime=DateTime(
                    date=Date((254, 12, 31, 255)), time=Time((23, 59, 59, 99))
                ),
                count=-1,
            )
        )
    )
    assert list(ack.resultFlags) == [0, 1, 0]
    assert ack.itemCount == 1
    assert is_status(records[0], logDisabled=True)


#
#   7.3.2.24.15 COV-Sampling Verification Test
#


async def test_7_3_2_24_15_cov_sampling(network, clock):
    iut_trend_log(network, loggingType=LoggingType.cov)
    await settle()
    td = TD(network, clock)

    async def make_change():
        value = await td.read("present-value", AV)
        await td.write("present-value", value + 5.0, AV)

    await td.write("enable", False)
    await td.write("record-count", 0)
    await td.write("log-interval", 0)
    await td.write("enable", True)
    await td.wait(10)
    await make_change()
    await td.wait(60)
    await make_change()
    await td.wait(90)
    await make_change()
    await td.wait(40)
    await make_change()
    await td.wait(NOTIFICATION_FAIL_TIME)
    await td.write("enable", False)
    n = await td.read("record-count")

    timestamps = []
    for x in range(1, 5):
        ack, records = await td.read_range(by_position(n - 5 + x, 1))
        assert list(ack.resultFlags) == [0, 0, 0]
        assert ack.itemCount == 1
        assert records[0].logDatum.logStatus is None
        timestamps.append(seconds(records[0]))

    assert timestamps[1] - timestamps[0] == pytest.approx(60, abs=1)
    assert timestamps[2] - timestamps[1] == pytest.approx(90, abs=1)
    assert timestamps[3] - timestamps[2] == pytest.approx(40, abs=1)


#
#   7.3.2.24.16 Interval Gathering of External Trends Test
#


async def test_7_3_2_24_16_external_polling(network, clock):
    network.source.add_object(analog_value(value=1.0, covIncrement=1.0))
    requests: List[Tuple[float, Any]] = []
    original = network.source.do_ReadPropertyRequest

    async def do_ReadPropertyRequest(apdu):
        requests.append((clock.time, apdu))
        await original(apdu)

    async def do_ReadPropertyMultipleRequest(apdu):
        raise AssertionError("ReadPropertyMultiple used")

    network.source.do_ReadPropertyRequest = do_ReadPropertyRequest
    network.source.do_ReadPropertyMultipleRequest = do_ReadPropertyMultipleRequest
    assert ReadPropertyMultipleRequest

    log_interval = 10
    iut_trend_log(
        network,
        enable=True,
        logInterval=log_interval * 100,
        logDeviceObjectProperty=source(device_identifier="device,20"),
    )
    await settle()

    await clock(log_interval + 0.5)
    assert len(requests) == 1
    await clock(log_interval)
    assert len(requests) == 2

    for _, apdu in requests:
        assert apdu.objectIdentifier == AV
        assert apdu.propertyIdentifier.attr == "presentValue"
    assert requests[1][0] - requests[0][0] == pytest.approx(log_interval)


#
#   7.3.2.24.18 Trigger Verification Test
#


async def test_7_3_2_24_18_trigger(network, clock):
    iut_trend_log(network, loggingType=LoggingType.triggered)
    await settle()
    td = TD(network, clock)

    await td.write("enable", False)
    await td.write("record-count", 0)
    await td.write("enable", True)
    await td.wait(10)
    await td.write("trigger", True)
    await td.wait(20)
    await td.write("trigger", True)
    await td.wait(40)
    await td.write("trigger", True)
    await td.wait(30)
    await td.write("enable", False)
    n = await td.read("record-count")

    # the last four records are the three triggered samples and the
    # log-disabled record
    timestamps = []
    for x in range(1, 5):
        ack, records = await td.read_range(by_position(n - 4 + x, 1))
        assert ack.itemCount == 1
        timestamps.append(seconds(records[0]))
    assert [r.logDatum.logStatus is None for r in records] == [False]

    assert timestamps[1] - timestamps[0] == pytest.approx(20, abs=1)
    assert timestamps[2] - timestamps[1] == pytest.approx(40, abs=1)
    assert timestamps[3] - timestamps[2] == pytest.approx(30, abs=1)
    assert not await td.read("trigger")
