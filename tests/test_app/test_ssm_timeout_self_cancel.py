"""
Test SSM Timeout Self Cancel
----------------------------

A timeout handler runs as a task kept in _timer_expired_request.  It retries by
calling indication() again, which calls set_state(), which calls stop_timer().
If stop_timer() cancels _timer_expired_request it cancels the running handler,
so when the send has to wait the retry is never sent, retryCount is never
restored and the request never aborts (see issue #222).
"""

from __future__ import annotations

import asyncio

import pytest

from bacpypes3.apdu import AbortPDU, AbortReason, ReadPropertyRequest
from bacpypes3.app import Application, DeviceInfoCache
from bacpypes3.appservice import ApplicationServiceAccessPoint
from bacpypes3.comm import Server, bind
from bacpypes3.debugging import ModuleLogger
from bacpypes3.pdu import Address

# some debugging
_debug = 0
_log = ModuleLogger(globals())

TIMEOUT_MS = 50
RETRIES = 3


class SilentLink(Server):
    """Counts what is sent and never answers.  A waiting link yields before
    each send, like a send that needs a route lookup or a reconnect."""

    def __init__(self, waits: bool) -> None:
        super().__init__()
        self.waits = waits
        self.sent = 0

    async def indication(self, pdu):
        if self.waits:
            await asyncio.sleep(0)
        self.sent += 1


@pytest.mark.parametrize("waits", [False, True])
async def test_retries_then_aborts(waits):
    app = Application()
    app.asap = ApplicationServiceAccessPoint(device_info_cache=DeviceInfoCache())
    app.asap.apduTimeout = TIMEOUT_MS
    app.asap.numberOfApduRetries = RETRIES
    link = SilentLink(waits)
    bind(app, app.asap, link)

    future = app.request(
        ReadPropertyRequest(
            objectIdentifier=("analogValue", 1),
            propertyIdentifier="presentValue",
            destination=Address("192.168.0.10"),
        )
    )

    # the first send and every retry go out, then the request is aborted
    with pytest.raises(AbortPDU) as exc_info:
        await asyncio.wait_for(future, TIMEOUT_MS / 1000 * (RETRIES + 1) * 10)
    assert exc_info.value.apduAbortRejectReason == AbortReason.noResponse
    assert link.sent == RETRIES + 1
    assert not app.asap.clientTransactions
