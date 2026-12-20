"""
Simple example that has a device object and a Program object whose
application program counts up in an Analog Value object once a second.

A client controls the program by writing Program_Change and watches it with
Program_State, for example from the built-in shell:

    $ python -m bacpypes3 ...
    > write <address> program,1 program-change run
    > read <address> program,1 program-state
    > read <address> analog-value,1 present-value
    > write <address> program,1 program-change halt

Run after Halt resumes counting where it left off, Restart starts again from
zero, and Unload stops the program and leaves it idle.
"""

import asyncio
from typing import Callable, Optional

from bacpypes3.argparse import SimpleArgumentParser
from bacpypes3.debugging import ModuleLogger, bacpypes_debugging
from bacpypes3.ipv4.app import Application
from bacpypes3.local.analog import AnalogValueObject
from bacpypes3.local.program import ProgramObject

# some debugging
_debug = 0
_log = ModuleLogger(globals())


@bacpypes_debugging
class CounterProgram(ProgramObject):
    """
    The application program, it counts up in the Present_Value of an
    Analog Value object.
    """

    _debug: Callable[..., None]
    _counter: AnalogValueObject

    def __init__(self, counter: AnalogValueObject, **kwargs) -> None:
        super().__init__(**kwargs)
        self._counter = counter

    async def load(self) -> None:
        if _debug:
            CounterProgram._debug("load")

    async def setup(self) -> None:
        """The initialization entry point, start counting from zero."""
        if _debug:
            CounterProgram._debug("setup")
        self._counter.presentValue = 0.0

    async def run(self) -> None:
        if _debug:
            CounterProgram._debug("run")
        while True:
            # a program that waits for some external event would await it
            # with self.waiting(...) so Program_State is WAITING meanwhile,
            # but Figure 12-3 ignores Restart while WAITING, so the pause
            # between counts is part of RUNNING
            await asyncio.sleep(1.0)
            self._counter.presentValue += 1.0
            self.programLocation = f"count {int(self._counter.presentValue)}"

    async def unload(self) -> None:
        if _debug:
            CounterProgram._debug("unload")


async def main() -> None:
    app: Optional[Application] = None
    try:
        args = SimpleArgumentParser().parse_args()
        if _debug:
            _log.debug("args: %r", args)

        # build an application
        app = Application.from_args(args)
        if _debug:
            _log.debug("app: %r", app)

        # the value the program changes
        counter = AnalogValueObject(
            objectIdentifier=("analogValue", 1),
            objectName="Counter",
            presentValue=0.0,
            statusFlags=[0, 0, 0, 0],
            eventState="normal",
            outOfService=False,
            units="noUnits",
        )
        app.add_object(counter)

        # the program, it is idle until a client writes Program_Change
        program = CounterProgram(
            counter,
            objectIdentifier=("program", 1),
            objectName="Counter Program",
            programLocation="",
            instanceOf="counter",
        )
        if _debug:
            _log.debug("program: %r", program)
        app.add_object(program)

        # like running forever
        await asyncio.Future()

    finally:
        if app:
            app.close()


if __name__ == "__main__":
    asyncio.run(main())
