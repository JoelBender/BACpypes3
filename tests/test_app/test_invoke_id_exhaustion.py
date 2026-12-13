"""
Test Invoke ID Exhaustion
-------------------------

Invoke IDs are 8 bits, so at most 256 confirmed requests can be outstanding to
one destination.  When they are all in use the request must be refused with an
out-of-resources abort, rather than searching for a free invoke ID forever
(see issue #221).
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


class SilentLink(Server):
    """Swallows every PDU and never answers."""

    async def indication(self, pdu):
        pass


def make_app() -> Application:
    app = Application()
    app.asap = ApplicationServiceAccessPoint(device_info_cache=DeviceInfoCache())
    bind(app, app.asap, SilentLink())
    return app


def read_request(destination: Address) -> ReadPropertyRequest:
    return ReadPropertyRequest(
        objectIdentifier=("analogValue", 1),
        propertyIdentifier="presentValue",
        destination=destination,
    )


async def test_all_invoke_ids_in_use():
    app = make_app()
    destination = Address("192.168.0.10")

    futures = [app.request(read_request(destination)) for _ in range(256)]
    invoke_ids = {apdu.apduInvokeID for apdu, _ in app._requests[destination]}
    assert len(invoke_ids) == 256

    # the 257th request to the same destination is refused
    future = app.request(read_request(destination))
    assert future.done()
    with pytest.raises(AbortPDU) as exc_info:
        future.result()
    assert exc_info.value.apduAbortRejectReason == AbortReason.outOfResources
    assert len(app._requests[destination]) == 256

    # another destination is not affected
    other = app.request(read_request(Address("192.168.0.11")))
    assert not other.done()

    for fut in futures + [other]:
        fut.cancel()
    await asyncio.sleep(0)


async def test_invoke_id_free_again():
    app = make_app()
    destination = Address("192.168.0.10")

    futures = [app.request(read_request(destination)) for _ in range(256)]

    # when one finishes its invoke ID can be used again
    futures[0].cancel()
    await asyncio.sleep(0)

    future = app.request(read_request(destination))
    assert not future.done()

    for fut in futures[1:] + [future]:
        fut.cancel()
    await asyncio.sleep(0)
