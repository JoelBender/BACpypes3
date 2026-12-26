"""
Test COV criteria
-----------------

Subscriptions to objects without a COV increment, which is not a property of
the multi-state objects and may be missing from the analog ones.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from bacpypes3.apdu import SubscribeCOVRequest
from bacpypes3.app import Application
from bacpypes3.local.analog import AnalogValueObject
from bacpypes3.local.device import DeviceObject
from bacpypes3.local.multistate import (
    MultiStateInputObject,
    MultiStateOutputObject,
    MultiStateValueObject,
)
from bacpypes3.pdu import Address
from bacpypes3.primitivedata import ObjectIdentifier, Real, Unsigned


@pytest.mark.parametrize(
    "object_class, object_identifier, values, kwargs",
    [
        (MultiStateInputObject, "multi-state-input,1", (1, 2), {"numberOfStates": 3}),
        (MultiStateOutputObject, "multi-state-output,1", (1, 2), {"numberOfStates": 3}),
        (MultiStateValueObject, "multi-state-value,1", (1, 2), {"numberOfStates": 3}),
        (AnalogValueObject, "analog-value,1", (1.0, 1.5), {}),
    ],
)
@pytest.mark.parametrize("lifetime", [60, 0, None])
async def test_subscribe_without_cov_increment(
    object_class, object_identifier, values, kwargs, lifetime
):
    value_class = Real if object_class is AnalogValueObject else Unsigned
    old_value, new_value = map(value_class, values)
    object_identifier = ObjectIdentifier(object_identifier)

    app = Application()
    app.add_object(
        DeviceObject(
            objectIdentifier=("device", 1),
            objectName="test-device",
            vendorIdentifier=999,
        )
    )
    obj = object_class(
        objectIdentifier=object_identifier,
        objectName="test-object",
        presentValue=old_value,
        **kwargs,
    )
    app.add_object(obj)
    app.response = AsyncMock()
    notifications = []
    app.request = MagicMock(side_effect=notifications.append)

    request = SubscribeCOVRequest(
        subscriberProcessIdentifier=1,
        monitoredObjectIdentifier=object_identifier,
        issueConfirmedNotifications=False,
        lifetime=lifetime,
    )
    request.pduSource = Address("192.0.2.10")
    await app.do_SubscribeCOVRequest(request)
    await asyncio.sleep(0)

    # a subscription without a lifetime, or with zero, does not expire
    (subscription,) = app._cov_detections[object_identifier].cov_subscriptions
    assert (subscription.cancel_handle is not None) == (lifetime == 60)

    await obj.write_property("presentValue", new_value)
    await asyncio.sleep(0)

    assert [
        notification.listOfValues[0].propertyValue.cast_out(value_class)
        for notification in notifications
    ] == [old_value, new_value]

    app.cancel_subscription(subscription)
