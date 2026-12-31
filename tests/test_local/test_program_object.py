#!/usr/bin/env python

"""
Test the local Program object
-----------------------------

The state transitions of Figure 12-3 (Clause 12.22) driven by writes to
Program_Change, the hooks of the application program, Reason_For_Halt,
Description_Of_Halt and Out_Of_Service, and the property monitors.
"""

import asyncio

import pytest

from bacpypes3.basetypes import (
    ProgramError,
    ProgramRequest,
    ProgramState,
    PropertyIdentifier,
)
from bacpypes3.errors import PropertyError
from bacpypes3.local.program import ProgramObject


class Program(ProgramObject):
    """Records the hooks that are called in `_calls`.  run() waits on `_go`
    with the program WAITING when `_wait` is set, then blocks until it is
    cancelled, or returns when `_finish` is set.  A hook raises the exception
    given for it in `_fail`, `_run_fn` replaces run(), and load() and unload()
    wait for the `_loading` and `_unloading` events when they are set.  The
    attributes that aren't properties start with an underscore."""

    def __init__(self, **kwargs):
        super().__init__(objectIdentifier=("program", 1), objectName="p", **kwargs)
        self._calls = []
        self._fail = {}
        self._wait = False
        self._finish = False
        self._loading = None
        self._go = asyncio.Event()
        self._run_fn = None
        self._unloading = None

    async def _hook(self, name):
        self._calls.append(name)
        if name in self._fail:
            raise self._fail[name]

    async def load(self):
        await self._hook("load")
        if self._loading is not None:
            await self._loading.wait()

    async def setup(self):
        await self._hook("setup")

    async def run(self):
        if self._run_fn is not None:
            return await self._run_fn()
        await self._hook("run")
        if self._finish:
            return
        if self._wait:
            await self.waiting(self._go.wait())
        await asyncio.Event().wait()

    async def unload(self):
        await self._hook("unload")
        if self._unloading is not None:
            await self._unloading.wait()


async def settle():
    """Let the program task run up to where it blocks."""
    for _ in range(5):
        await asyncio.sleep(0)


async def request(p, value):
    await p.write_property("programChange", value)
    await p._program_change_task
    assert p.programChange == ProgramRequest.ready
    await settle()


async def running():
    p = Program()
    await request(p, "run")
    assert p.programState == ProgramState.running
    return p


def error_code(err):
    return err.value.errorCode


async def test_defaults():
    p = Program()
    assert p.programState == ProgramState.idle
    assert p.programChange == ProgramRequest.ready
    assert p.reasonForHalt == ProgramError.normal
    assert p.descriptionOfHalt == ""
    assert p.outOfService
    assert p.statusFlags[3] == 1


@pytest.mark.parametrize("value", ["load", "run", "restart"])
async def test_idle_to_running(value):
    """Load, Run and Restart all load, set up and run the program."""
    p = Program()
    await request(p, value)
    assert p.programState == ProgramState.running
    assert p._calls == ["load", "setup", "run"]
    assert not p.outOfService
    assert p.statusFlags[3] == 0


@pytest.mark.parametrize(
    "state, values",
    [
        ("idle", ["ready", "halt", "unload"]),
        ("running", ["ready", "run"]),
        ("waiting", ["ready", "load", "run", "restart"]),
        ("halted", ["ready", "halt"]),
    ],
)
async def test_ignored(state, values):
    p = Program()
    p._wait = True
    if state != "idle":
        await request(p, "run")
    if state == "running":
        p._go.set()
        await settle()
    if state == "halted":
        await request(p, "halt")
    assert p.programState == ProgramState(state)

    calls = list(p._calls)
    for value in values:
        await request(p, value)
        assert p.programState == ProgramState(state)
    assert p._calls == calls


async def test_loading():
    p = Program()
    p._loading = asyncio.Event()
    await request(p, "load")
    assert p.programState == ProgramState.loading
    assert p.outOfService

    # everything but Unload is ignored while loading
    for value in ("ready", "load", "run", "halt", "restart"):
        await request(p, value)
        assert p.programState == ProgramState.loading

    p._loading.set()
    await settle()
    assert p.programState == ProgramState.running
    assert p._calls == ["load", "setup", "run"]


async def test_unload_while_loading():
    p = Program()
    p._loading = asyncio.Event()
    await request(p, "load")
    await request(p, "unload")
    assert p.programState == ProgramState.idle
    assert p._calls == ["load", "unload"]
    assert p.outOfService


async def test_load_failed():
    p = Program()
    p._fail["load"] = RuntimeError("no such program")
    await request(p, "run")
    assert p.programState == ProgramState.idle
    assert p.reasonForHalt == ProgramError.loadFailed
    assert p.descriptionOfHalt == "no such program"
    assert p.outOfService

    # try again
    del p._fail["load"]
    await request(p, "run")
    assert p.programState == ProgramState.running
    assert p.reasonForHalt == ProgramError.normal
    assert p.descriptionOfHalt == ""


async def test_halt_and_run():
    p = await running()
    await request(p, "halt")
    assert p.programState == ProgramState.halted
    assert p.reasonForHalt == ProgramError.program
    assert not p.outOfService

    # Run resumes the program without setting it up again
    await request(p, "run")
    assert p.programState == ProgramState.running
    assert p.reasonForHalt == ProgramError.normal
    assert p._calls == ["load", "setup", "run", "run"]


@pytest.mark.parametrize("value", ["load", "restart"])
async def test_restart(value):
    """Load and Restart set up and run a halted or running program, without
    loading it again."""
    p = await running()
    await request(p, value)
    assert p.programState == ProgramState.running
    assert p._calls == ["load", "setup", "run", "setup", "run"]

    await request(p, "halt")
    await request(p, value)
    assert p.programState == ProgramState.running
    assert p._calls[-2:] == ["setup", "run"]
    assert p._calls.count("load") == 1


@pytest.mark.parametrize("state", ["running", "waiting", "halted"])
async def test_unload(state):
    p = Program()
    p._wait = state == "waiting"
    await request(p, "run")
    if state == "halted":
        await request(p, "halt")
    assert p.programState == ProgramState(state)

    await request(p, "unload")
    assert p.programState == ProgramState.idle
    assert p._calls[-1] == "unload"
    assert p.outOfService

    # the next run loads the program again
    await request(p, "run")
    assert p._calls[-3:] == ["load", "setup", "run"]


async def test_unloading_ignores_requests():
    p = await running()
    unloading = p._unloading = asyncio.Event()
    await request(p, "unload")
    assert p.programState == ProgramState.unloading
    for value in ("ready", "load", "run", "halt", "restart", "unload"):
        await request(p, value)
        assert p.programState == ProgramState.unloading

    unloading.set()
    await settle()
    assert p.programState == ProgramState.idle


async def test_internal_error():
    p = Program()
    p._fail["run"] = ValueError("divide by zero")
    await request(p, "run")
    assert p.programState == ProgramState.halted
    assert p.reasonForHalt == ProgramError.internal
    assert p.descriptionOfHalt == "divide by zero"


async def test_run_returns():
    p = Program()
    p._finish = True
    await request(p, "run")
    assert p.programState == ProgramState.halted
    assert p.reasonForHalt == ProgramError.normal


async def test_waiting():
    p = Program()
    p._wait = True
    await request(p, "run")
    assert p.programState == ProgramState.waiting

    p._go.set()
    await settle()
    assert p.programState == ProgramState.running


async def test_halt_while_waiting():
    p = Program()
    p._wait = True
    await request(p, "run")
    await request(p, "halt")
    assert p.programState == ProgramState.halted
    assert p.reasonForHalt == ProgramError.program


async def test_program_halts_itself():
    p = Program()

    async def run():
        p.halt(ProgramError.other, "out of paper")
        await asyncio.sleep(0)

    p._run_fn = run
    await request(p, "run")
    assert p.programState == ProgramState.halted
    assert p.reasonForHalt == ProgramError.other
    assert p.descriptionOfHalt == "out of paper"

    with pytest.raises(RuntimeError):
        p.halt()


async def test_request_pending():
    """Program_Change can't be written until the previous request has been
    honored."""
    p = await running()
    finishing = asyncio.Event()

    async def run():
        try:
            await asyncio.Event().wait()
        finally:
            await finishing.wait()

    p._run_fn = run
    await request(p, "restart")

    await p.write_property("programChange", "halt")
    assert p.programChange == ProgramRequest.halt
    with pytest.raises(PropertyError) as err:
        await p.write_property("programChange", "run")
    assert error_code(err) == "writeAccessDenied"

    finishing.set()
    await p._program_change_task
    assert p.programChange == ProgramRequest.ready
    assert p.programState == ProgramState.halted


@pytest.mark.parametrize(
    "attr, value",
    [
        ("programState", "running"),
        ("reasonForHalt", "other"),
        ("descriptionOfHalt", "nope"),
        ("outOfService", False),
    ],
)
async def test_read_only(attr, value):
    p = Program()
    with pytest.raises(PropertyError) as err:
        await p.write_property(attr, value)
    assert error_code(err) == "writeAccessDenied"


async def test_invalid_request():
    p = Program()
    for value in (99, "bogus"):
        with pytest.raises(PropertyError) as err:
            await p.write_property("programChange", value)
        assert error_code(err) == "valueOutOfRange"
    with pytest.raises(PropertyError) as err:
        await p.write_property("programChange", "run", index=1)
    assert error_code(err) == "propertyIsNotAnArray"
    assert p.programState == ProgramState.idle


async def test_property_identifier():
    p = Program()
    await p.write_property(PropertyIdentifier.programChange, ProgramRequest.run)
    await p._program_change_task
    await settle()
    assert p.programState == ProgramState.running


async def test_monitor():
    p = Program()
    p._wait = True
    changes = []
    p._property_monitors["programState"].append(
        lambda old, new: changes.append((old.attr, new.attr))
    )

    await request(p, "run")
    p._go.set()
    await settle()
    await request(p, "halt")
    await request(p, "unload")
    assert changes == [
        ("idle", "loading"),
        ("loading", "running"),
        ("running", "waiting"),
        ("waiting", "running"),
        ("running", "halted"),
        ("halted", "unloading"),
        ("unloading", "idle"),
    ]


async def test_waiting_exception():
    """A program that handles an exception from what it waits for, such as a
    timeout, is RUNNING again."""
    p = Program()

    async def run():
        try:
            await p.waiting(asyncio.wait_for(asyncio.Event().wait(), 0.01))
        except asyncio.TimeoutError:
            p._calls.append(str(p.programState))
        await asyncio.Event().wait()

    p._run_fn = run
    await request(p, "run")
    await asyncio.sleep(0.05)
    assert p._calls == ["load", "setup", "running"]
    assert p.programState == ProgramState.running

    # it can be restarted
    p._calls.clear()
    await request(p, "restart")
    await asyncio.sleep(0.05)
    assert p._calls == ["setup", "running"]


async def test_waiting_halted():
    """An exception after the program halted itself doesn't change the state."""
    p = Program()

    async def fail():
        p.halt(description="gave up")
        raise ValueError()

    async def run():
        await p.waiting(fail())

    p._run_fn = run
    await request(p, "run")
    await settle()
    assert p.programState == ProgramState.halted
    assert p.descriptionOfHalt == "gave up"


async def test_pre_delete():
    p = await running()
    task = p._program_task
    p._pre_delete()
    await settle()
    assert task.cancelled()


@pytest.mark.parametrize(
    "value, state",
    [("halt", "halted"), ("run", "running"), ("restart", "running")],
)
async def test_state_when_ready(value, state):
    """When Program_Change is back to READY the new state already shows."""
    p = await running()
    if value != "halt":
        await request(p, "halt")
    await p.write_property("programChange", value)
    await p._program_change_task
    assert p.programChange == ProgramRequest.ready
    assert p.programState == ProgramState(state)
