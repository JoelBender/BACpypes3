"""
Test Trend Log remote sources
-----------------------------

A Trend Log in one device logging a property of an object in another device
on a virtual network, by polling with ReadProperty and by COV subscription.
"""

from __future__ import annotations

from typing import List, Tuple

import pytest

from bacpypes3.apdu import SimpleAckPDU
from bacpypes3.basetypes import EventState, LoggingType, Reliability
from bacpypes3.local.trendlog import TrendLogObject

from .trendlog_support import (
    Network,
    analog_value,
    data_records,
    describe_all,
    seconds,
    settle,
    source,
    use_virtual_time,
)


@pytest.fixture
async def clock(monkeypatch, clocked_test):
    use_virtual_time(monkeypatch)
    yield clocked_test


@pytest.fixture
async def network(clock):
    network = Network()
    network.av = analog_value(value=10.0, covIncrement=0.5)
    network.source.add_object(network.av)
    try:
        yield network
    finally:
        for obj in list(network.logger.objectIdentifier.values()):
            if isinstance(obj, TrendLogObject):
                network.logger.delete_object(obj)
        network.close()


def remote_trend_log(network: Network, **kwargs) -> TrendLogObject:
    params = dict(
        objectIdentifier=("trend-log", 1),
        objectName="tl",
        enable=True,
        bufferSize=100,
        logDeviceObjectProperty=source(device_identifier="device,20"),
        loggingType=LoggingType.polled,
        logInterval=1000,
    )
    params.update(kwargs)
    tl = TrendLogObject(**params)
    network.logger.add_object(tl)
    return tl


def record_subscriptions(network: Network, clock, ack_only: bool = False):
    """
    Keep track of the SubscribeCOV requests the source device gets, as
    (time, process identifier, confirmed, lifetime).
    """
    requests: List[Tuple[float, int, bool, int]] = []
    original = network.source.do_SubscribeCOVRequest

    async def do_SubscribeCOVRequest(apdu):
        requests.append(
            (
                clock.time,
                apdu.subscriberProcessIdentifier,
                bool(apdu.issueConfirmedNotifications),
                apdu.lifetime,
            )
        )
        if ack_only:
            await network.source.response(SimpleAckPDU(context=apdu))
        else:
            await original(apdu)

    network.source.do_SubscribeCOVRequest = do_SubscribeCOVRequest
    return requests


async def test_remote_polled(network, clock):
    tl = remote_trend_log(network)
    await settle()
    await clock(15)
    network.av.presentValue = 12.5
    await clock(10)

    assert describe_all(tl) == [10.0, 12.5]
    assert [seconds(r) for r in tl.log_buffer] == [10, 20]


async def test_remote_polled_unknown_object(network, clock):
    tl = remote_trend_log(
        network,
        logDeviceObjectProperty=source(
            object_identifier="analog-value,99", device_identifier="device,20"
        ),
    )
    await settle()
    await clock(15)
    assert describe_all(tl) == [("failure", "unknownObject")]


async def test_remote_unreachable(network, clock):
    tl = remote_trend_log(
        network, logDeviceObjectProperty=source(device_identifier="device,99")
    )
    await settle()
    await clock(30)

    # the who-is goes unanswered
    assert describe_all(tl) == [("failure", "timeout"), ("failure", "timeout")]


async def test_remote_cov(network, clock):
    requests = record_subscriptions(network, clock)
    tl = remote_trend_log(
        network, loggingType=LoggingType.cov, covResubscriptionInterval=60
    )
    await settle()
    await clock(1)

    # the initial notification is recorded
    assert describe_all(tl) == [10.0]
    assert list(tl.log_buffer[0].statusFlags) == [0, 0, 0, 0]

    await clock(10)
    network.av.presentValue = 11.0
    await clock(1)
    assert describe_all(tl) == [10.0, 11.0]
    assert seconds(tl.log_buffer[1]) == 11

    # confirmed, twice the interval, renewed every interval with the same id
    await clock(130)
    assert [(t, confirmed, lifetime) for t, _, confirmed, lifetime in requests] == [
        (0, True, 120),
        (60, True, 120),
        (120, True, 120),
    ]
    assert len({process_id for _, process_id, _, _ in requests}) == 1

    # each renewal gets a notification, still no fault
    assert tl.reliability == Reliability.noFaultDetected
    assert tl.eventState == EventState.normal
    assert len(data_records(tl)) == 4


async def test_remote_cov_no_notifications(network, clock):
    requests = record_subscriptions(network, clock, ack_only=True)
    tl = remote_trend_log(
        network, loggingType=LoggingType.cov, covResubscriptionInterval=60
    )
    await settle()
    await clock(30)
    assert tl.eventState == EventState.normal

    # a whole interval without a notification
    await clock(31)
    assert tl.reliability == Reliability.communicationFailure
    assert tl.eventState == EventState.fault
    assert list(tl.statusFlags)[:2] == [1, 1]
    assert describe_all(tl) == [("failure", "timeout")]

    # it subscribes again right away
    assert [t for t, _, _, _ in requests] == [0, 60]

    # the source device starts working
    network.source.do_SubscribeCOVRequest = type(
        network.source
    ).do_SubscribeCOVRequest.__get__(network.source)
    await clock(65)
    assert tl.reliability == Reliability.noFaultDetected
    assert tl.eventState == EventState.normal
    assert describe_all(tl)[-1] == 10.0


async def test_remote_cov_unknown_object(network, clock):
    tl = remote_trend_log(
        network,
        loggingType=LoggingType.cov,
        covResubscriptionInterval=60,
        logDeviceObjectProperty=source(
            object_identifier="analog-value,99", device_identifier="device,20"
        ),
    )
    await settle()
    await clock(1)
    assert describe_all(tl) == [("failure", "unknownObject")]
    assert tl.eventState == EventState.fault

    # it tries again after an interval
    await clock(60)
    assert describe_all(tl) == [("failure", "unknownObject")] * 2


async def test_remote_cov_disable(network, clock):
    tl = remote_trend_log(
        network, loggingType=LoggingType.cov, covResubscriptionInterval=60
    )
    await settle()
    await clock(1)
    tl.enable = False
    await clock(1)
    network.av.presentValue = 20.0
    await clock(1)

    assert describe_all(tl) == [10.0, ("status", "disabled")]
    assert tl._cov_task is None


async def test_remote_cov_renewal_fails(network, clock):
    requests = record_subscriptions(network, clock)
    tl = remote_trend_log(
        network, loggingType=LoggingType.cov, covResubscriptionInterval=60
    )
    await settle()
    await clock(1)
    assert describe_all(tl) == [10.0]

    # the object goes away and the renewal at 60 fails, the window that
    # ends at 120 has no notification so it starts over with a new
    # subscription, which also fails
    network.source.delete_object(network.av)
    await clock(70)
    assert [t for t, _, _, _ in requests] == [0, 60]
    assert tl.eventState == EventState.normal

    await clock(60)
    assert [t for t, _, _, _ in requests] == [0, 60, 120]
    assert describe_all(tl) == [
        10.0,
        ("failure", "timeout"),
        ("failure", "unknownObject"),
    ]
    assert tl.eventState == EventState.fault
