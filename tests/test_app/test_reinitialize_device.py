#!/usr/bin/env python

"""
Test ReinitializeDevice
-----------------------

Clause 16.4: ACTIVATE_CHANGES validates the pending Network Port changes,
returns Result(+) and then activates them; a failed validation is PROPERTY
INVALID_CONFIGURATION_DATA, a Network Port command in progress is DEVICE
CONFIGURATION_IN_PROGRESS, a wrong or missing password is SECURITY
PASSWORD_FAILURE, and the other states are not supported.
"""

import asyncio
import types

import pytest

from bacpypes3.apdu import ReinitializeDeviceRequest, SimpleAckPDU
from bacpypes3.app import Application
from bacpypes3.basetypes import NetworkPortCommand
from bacpypes3.errors import ExecutionError
from bacpypes3.local.networkport import NetworkPortObject
from bacpypes3.pdu import Address

ADDRESS = Address("1.2.3.4")


class ReinitializeApplication(Application):
    """Keeps the responses and the requests, and the order of events."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.events = []
        self.requests = []

    async def response(self, apdu):
        self.events.append(apdu)

    def request(self, apdu):
        self.requests.append(apdu)
        future = asyncio.Future()
        future.set_result(SimpleAckPDU())
        return future


@pytest.fixture
async def app():
    app = ReinitializeApplication()
    yield app
    app.close()


def request(state="activate-changes", password=None):
    apdu = ReinitializeDeviceRequest(reinitializedStateOfDevice=state, source=ADDRESS)
    if password is not None:
        apdu.password = password
    return apdu


async def error(app, apdu):
    with pytest.raises(ExecutionError) as err:
        await app.do_ReinitializeDeviceRequest(apdu)
    return err.value.errorClass, err.value.errorCode


async def test_services_supported(app):
    assert app.get_services_supported()["reinitialize-device"]


async def test_activate_after_response(app):
    async def apply():
        app.events.append("applied")

    app.prepare_changes = lambda: [apply]
    await app.do_ReinitializeDeviceRequest(request())

    # the Result(+) first, then the changes
    assert len(app.events) == 1 and isinstance(app.events[0], SimpleAckPDU)
    for _ in range(3):
        await asyncio.sleep(0)
    assert app.events[1:] == ["applied"]


async def test_nothing_pending(app):
    await app.do_ReinitializeDeviceRequest(request())
    assert isinstance(app.events[0], SimpleAckPDU)


async def test_validation_fails(app):
    def prepare_changes():
        raise ExecutionError("security", "certificateInvalid")

    app.prepare_changes = prepare_changes
    assert await error(app, request()) == ("property", "invalidConfigurationData")
    assert app.events == []


async def test_configuration_in_progress(app):
    port = NetworkPortObject(
        objectIdentifier=("network-port", 1), objectName="port", changesPending=False
    )
    port.command = NetworkPortCommand.generateCsrFile
    app.objectIdentifier[port.objectIdentifier] = port
    assert await error(app, request()) == ("device", "configurationInProgress")

    port.command = NetworkPortCommand.idle
    await app.do_ReinitializeDeviceRequest(request())
    assert isinstance(app.events[0], SimpleAckPDU)


@pytest.mark.parametrize("state", ["coldstart", "warmstart", "start-backup"])
async def test_not_supported(app, state):
    assert await error(app, request(state)) == (
        "services",
        "optionalFunctionalityNotSupported",
    )


async def test_password(app):
    app.device_object = types.SimpleNamespace(_reinitialize_password="secret")
    for apdu in (request(), request(password="wrong")):
        assert await error(app, apdu) == ("security", "passwordFailure")

    # checked before the state
    assert await error(app, request("coldstart")) == ("security", "passwordFailure")

    await app.do_ReinitializeDeviceRequest(request(password="secret"))
    assert isinstance(app.events[0], SimpleAckPDU)


async def test_client(app):
    await app.reinitialize_device(ADDRESS, "activate-changes", password="secret")
    (apdu,) = app.requests
    assert apdu.pduDestination == ADDRESS
    assert apdu.reinitializedStateOfDevice == (
        ReinitializeDeviceRequest.ReinitializedStateOfDevice.activateChanges
    )
    assert apdu.password == "secret"
