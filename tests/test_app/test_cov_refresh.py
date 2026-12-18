"""
Test COV subscription refresh
-----------------------------

The change_of_value() subscription context renews the subscription just
before the lifetime runs out, or every `refresh` seconds when it is given.
"""

from __future__ import annotations

from typing import List

import pytest

from bacpypes3.primitivedata import ObjectIdentifier

from ..test_local.trendlog_support import Network, analog_value, settle

AV = ObjectIdentifier("analog-value,1")


@pytest.fixture
async def network(clocked_test):
    network = Network()
    network.source.add_object(analog_value(value=1.0, covIncrement=1.0))
    network.requests: List[float] = []
    network.cancels: List[float] = []
    original = network.source.do_SubscribeCOVRequest

    async def do_SubscribeCOVRequest(apdu):
        if apdu.lifetime is None:
            network.cancels.append(clocked_test.time)
        else:
            network.requests.append((clocked_test.time, apdu.lifetime))
        await original(apdu)

    network.source.do_SubscribeCOVRequest = do_SubscribeCOVRequest
    try:
        yield network
    finally:
        network.close()


async def test_refresh_before_lifetime(network, clocked_test):
    async with network.logger.change_of_value(
        network.source_address, AV, lifetime=10
    ) as scm:
        await clocked_test(20)
        assert scm.refresh is None

    assert network.requests == [(0, 10), (8, 10), (16, 10)]
    assert network.cancels == [20]


async def test_refresh_interval(network, clocked_test):
    async with network.logger.change_of_value(
        network.source_address, AV, lifetime=100, refresh=30
    ):
        await clocked_test(95)

    assert network.requests == [(0, 100), (30, 100), (60, 100), (90, 100)]


async def test_exit_cancels_refresh(network, clocked_test):
    async with network.logger.change_of_value(
        network.source_address, AV, lifetime=100, refresh=30
    ) as scm:
        await clocked_test(29)
    await settle()
    assert scm.refresh_subscription_handle.cancelled()

    await clocked_test(60)
    assert [t for t, _ in network.requests] == [0]
    assert network.cancels == [29]
