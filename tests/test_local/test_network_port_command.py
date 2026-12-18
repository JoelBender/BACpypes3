#!/usr/bin/env python

"""
Test the Command property of the local Network Port object
-----------------------------------------------------------

Clause 12.56.17: a supported command is carried out and Command returns to
IDLE, an unsupported one is OPTIONAL_FUNCTIONALITY_NOT_SUPPORTED, IDLE is
VALUE_OUT_OF_RANGE, a command in progress is BUSY, and with Changes_Pending
TRUE only DISCARD_CHANGES and VALIDATE_CHANGES can be written.
"""

import pytest

from bacpypes3.basetypes import NetworkPortCommand, PropertyIdentifier
from bacpypes3.errors import ExecutionError
from bacpypes3.local.networkport import NetworkPortObject


def port():
    return NetworkPortObject(
        objectIdentifier=("network-port", 1),
        objectName="port",
        changesPending=False,
    )


async def write(obj, value):
    with pytest.raises(ExecutionError) as err:
        await obj.write_property("command", value)
    return err.value.errorClass, err.value.errorCode


async def test_no_commands():
    obj = port()
    assert obj.command is None
    assert await write(obj, "generate-csr-file") == (
        "property",
        "optionalFunctionalityNotSupported",
    )


async def test_supported_command():
    obj = port()
    seen = []

    async def handler():
        # the command is the value of the property while it is carried out
        seen.append(obj.command)

    obj.set_command_handler("generate-csr-file", handler)
    assert obj.command == NetworkPortCommand.idle

    await obj.write_property(PropertyIdentifier.command, NetworkPortCommand(8))
    assert seen == [NetworkPortCommand.generateCsrFile]
    assert obj.command == NetworkPortCommand.idle

    # the others are still not supported, and IDLE is not a command
    assert await write(obj, "restart-port") == (
        "property",
        "optionalFunctionalityNotSupported",
    )
    assert await write(obj, "idle") == ("property", "valueOutOfRange")
    with pytest.raises(ValueError):
        obj.set_command_handler("idle", handler)


async def test_busy_and_pending():
    obj = port()

    async def handler():
        pass

    obj.set_command_handler("generate-csr-file", handler)
    obj.set_command_handler("validate-changes", handler)

    obj.command = NetworkPortCommand.generateCsrFile
    assert await write(obj, "validate-changes") == ("object", "busy")
    obj.command = NetworkPortCommand.idle

    obj.changesPending = True
    assert await write(obj, "generate-csr-file") == (
        "property",
        "invalidValueInThisState",
    )
    await obj.write_property("command", "validate-changes")
    assert obj.command == NetworkPortCommand.idle


async def test_handler_failure():
    obj = port()

    async def broken():
        raise OSError("disk full")

    async def refused():
        raise ExecutionError("security", "certificateInvalid")

    obj.set_command_handler("generate-csr-file", broken)
    assert await write(obj, "generate-csr-file") == ("device", "operationalProblem")
    assert obj.command == NetworkPortCommand.idle

    obj.set_command_handler("generate-csr-file", refused)
    assert await write(obj, "generate-csr-file") == ("security", "certificateInvalid")
    assert obj.command == NetworkPortCommand.idle


async def test_other_properties():
    obj = port()
    await obj.write_property("changesPending", True)
    assert obj.changesPending
