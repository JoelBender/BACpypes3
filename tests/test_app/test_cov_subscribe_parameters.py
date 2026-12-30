"""
Test SubscribeCOV Parameters
----------------------------

If the Lifetime parameter is present then the Issue Confirmed Notifications
parameter shall be present (Clause 13.14.1.1).  A new subscription with a
Lifetime and no Issue Confirmed Notifications is rejected with
missing-required-parameter rather than taken as a request for unconfirmed
notifications.  A renewal like that keeps the notification mode it has (see
test_cov_renew.py).

Accepting the renewal differs from Clause 13.14.1.1 of 135-2024, where only
the presence of Issue Confirmed Notifications marks a re-subscription.  It is
kept on purpose for clients that renew that way.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from bacpypes3.apdu import (
    RejectPDU,
    RejectReason,
    SimpleAckPDU,
    SubscribeCOVRequest,
)
from bacpypes3.app import Application
from bacpypes3.errors import MissingRequiredParameter
from bacpypes3.local.analog import AnalogInputObject
from bacpypes3.local.device import DeviceObject
from bacpypes3.pdu import Address
from bacpypes3.primitivedata import ObjectIdentifier

CLIENT = Address("192.0.2.10")
AI = ObjectIdentifier("analogInput,0")


@pytest.fixture
def app():
    app = Application()
    app.add_object(
        DeviceObject(
            objectIdentifier=("device", 1),
            objectName="test-device",
            vendorIdentifier=999,
        )
    )
    app.add_object(
        AnalogInputObject(
            objectIdentifier=("analogInput", 0),
            objectName="ai0",
            presentValue=1.0,
        )
    )
    app.response = AsyncMock()
    app.request = MagicMock(return_value=None)
    return app


def subscribe(confirmed=None, lifetime=None, obj_id=AI) -> SubscribeCOVRequest:
    request = SubscribeCOVRequest(
        subscriberProcessIdentifier=1,
        monitoredObjectIdentifier=obj_id,
        issueConfirmedNotifications=confirmed,
        lifetime=lifetime,
    )
    request.pduSource = CLIENT
    request.apduInvokeID = 1
    return request


def subscriptions(app):
    detection = app._cov_detections.get(AI)
    return detection.cov_subscriptions if detection else []


async def test_lifetime_without_confirmed_is_rejected(app):
    """Nothing is left attached to the object either."""
    with pytest.raises(MissingRequiredParameter):
        await app.do_SubscribeCOVRequest(subscribe(lifetime=120))
    assert AI not in app._cov_detections


async def test_reject_pdu_is_sent(app):
    await app.indication(subscribe(lifetime=120))
    await asyncio.sleep(0)

    app.response.assert_awaited_once()
    (response,) = app.response.await_args.args
    assert isinstance(response, RejectPDU)
    assert response.apduAbortRejectReason == RejectReason.missingRequiredParameter
    assert subscriptions(app) == []


async def test_new_subscription_beside_another_is_rejected(app):
    """Another subscriber's subscription to the object isn't a renewal."""
    await app.do_SubscribeCOVRequest(subscribe(confirmed=True, lifetime=300))
    await asyncio.sleep(0)
    (cov,) = subscriptions(app)

    other = subscribe(lifetime=60)
    other.subscriberProcessIdentifier = 2
    with pytest.raises(MissingRequiredParameter):
        await app.do_SubscribeCOVRequest(other)
    assert subscriptions(app) == [cov]
    assert cov.confirmed and cov.lifetime == 300

    app.cancel_subscription(cov)


async def test_renewal_keeps_its_mode(app):
    """A renewal with a Lifetime and no Issue Confirmed Notifications."""
    await app.do_SubscribeCOVRequest(subscribe(confirmed=True, lifetime=300))
    await asyncio.sleep(0)
    (cov,) = subscriptions(app)

    await app.do_SubscribeCOVRequest(subscribe(lifetime=60))
    await asyncio.sleep(0)
    assert subscriptions(app) == [cov]
    assert cov.confirmed and cov.lifetime == 60
    assert isinstance(app.response.await_args.args[0], SimpleAckPDU)

    app.cancel_subscription(cov)


@pytest.mark.parametrize("confirmed", [False, True])
async def test_confirmed_without_lifetime_is_indefinite(app, confirmed):
    await app.do_SubscribeCOVRequest(subscribe(confirmed=confirmed))
    await asyncio.sleep(0)
    (cov,) = subscriptions(app)
    assert cov.confirmed == confirmed
    assert cov.lifetime == 0
    assert isinstance(app.response.await_args.args[0], SimpleAckPDU)

    app.cancel_subscription(cov)


async def test_cancellation_still_succeeds(app):
    await app.do_SubscribeCOVRequest(subscribe(confirmed=False, lifetime=300))
    await asyncio.sleep(0)
    assert len(subscriptions(app)) == 1

    await app.do_SubscribeCOVRequest(subscribe())
    await asyncio.sleep(0)
    assert subscriptions(app) == []
    assert isinstance(app.response.await_args.args[0], SimpleAckPDU)
