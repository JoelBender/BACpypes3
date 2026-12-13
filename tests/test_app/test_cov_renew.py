#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Test COV Subscription Renewal
-----------------------------

Renewing an existing COV subscription via SubscribeCOVRequest should update
both its lifetime and its confirmed/unconfirmed notification mode.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

from bacpypes3.apdu import (
    ConfirmedCOVNotificationRequest,
    SubscribeCOVRequest,
    UnconfirmedCOVNotificationRequest,
)
from bacpypes3.app import Application
from bacpypes3.local.analog import AnalogInputObject
from bacpypes3.local.device import DeviceObject
from bacpypes3.pdu import Address
from bacpypes3.primitivedata import ObjectIdentifier


async def test_subscribe_cov_renewal_updates_confirmed_mode():
    app = Application()
    device = DeviceObject(
        objectIdentifier=("device", 1),
        objectName="test-device",
        vendorIdentifier=999,
    )
    app.add_object(device)
    obj = AnalogInputObject(
        objectIdentifier=("analogInput", 0),
        objectName="ai0",
        presentValue=1.0,
    )
    app.add_object(obj)
    app.response = AsyncMock()
    sent_apdus = []
    app.request = MagicMock(side_effect=lambda apdu: sent_apdus.append(apdu) and None)

    client_addr = Address("192.0.2.10")
    obj_id = ObjectIdentifier("analogInput,0")

    def make_request(confirmed, lifetime=120):
        req = SubscribeCOVRequest(
            subscriberProcessIdentifier=1,
            monitoredObjectIdentifier=obj_id,
            issueConfirmedNotifications=confirmed,
            lifetime=lifetime,
        )
        req.pduSource = client_addr
        return req

    # Initial unconfirmed subscription
    await app.do_SubscribeCOVRequest(make_request(confirmed=False, lifetime=120))
    await asyncio.sleep(0)
    subs = app._cov_detections[obj_id].cov_subscriptions
    assert len(subs) == 1
    assert not subs[0].confirmed
    assert subs[0].lifetime == 120
    assert isinstance(sent_apdus[-1], UnconfirmedCOVNotificationRequest)

    # Renew as confirmed
    await app.do_SubscribeCOVRequest(make_request(confirmed=True, lifetime=180))
    await asyncio.sleep(0)
    assert len(subs) == 1
    assert subs[0].confirmed
    assert subs[0].lifetime == 180
    assert isinstance(sent_apdus[-1], ConfirmedCOVNotificationRequest)

    # Renew back to unconfirmed
    await app.do_SubscribeCOVRequest(make_request(confirmed=False, lifetime=240))
    await asyncio.sleep(0)
    assert len(subs) == 1
    assert not subs[0].confirmed
    assert subs[0].lifetime == 240
    assert isinstance(sent_apdus[-1], UnconfirmedCOVNotificationRequest)

    # Renew with issueConfirmedNotifications omitted keeps current mode
    await app.do_SubscribeCOVRequest(make_request(confirmed=None, lifetime=300))
    await asyncio.sleep(0)
    assert len(subs) == 1
    assert not subs[0].confirmed
    assert subs[0].lifetime == 300
    assert isinstance(sent_apdus[-1], UnconfirmedCOVNotificationRequest)

    # Clean up scheduled cancel timer
    app.cancel_subscription(subs[0])
