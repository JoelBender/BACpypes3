"""
Simple example that sends ReadRange requests.
"""

import asyncio
import re
from typing import Callable

from bacpypes3.apdu import ErrorRejectAbortNack
from bacpypes3.app import Application
from bacpypes3.argparse import SimpleArgumentParser
from bacpypes3.cmd import Cmd
from bacpypes3.comm import bind
from bacpypes3.console import Console
from bacpypes3.constructeddata import AnyAtomic
from bacpypes3.debugging import ModuleLogger, bacpypes_debugging
from bacpypes3.pdu import Address
from bacpypes3.primitivedata import ObjectIdentifier

# some debugging
_debug = 0
_log = ModuleLogger(globals())

# 'property[index]' matching
property_index_re = re.compile(r"^([0-9A-Za-z-]+)(?:\[([0-9]+)\])?$")

# globals
app: Application


@bacpypes_debugging
class SampleCmd(Cmd):
    """
    Sample Cmd
    """

    _debug: Callable[..., None]

    async def do_read_range(
        self,
        address: Address,
        object_identifier: ObjectIdentifier,
        property_identifier: str,
        _type: str = "t",
        first: str = None,
        date: str = "2023-10-18",
        time: str = "10:00:00",
        count: int = -2,
        # arr_index: Optional[int] = None
    ) -> None:
        """
        usage: read_range address object_identifier property_identifier type first date time count

        type is one of:
            p - by position, uses first and count
            s - by sequence number, uses first and count
            t - by time, uses date and time and count
        first: the position (starting at 1) or sequence number of the
            reference item
        date: "YYYY-mm-DD", time: "HH:MM:SS"
        count: positive for the reference item and the ones after it (by time,
            items newer than the reference time), negative for the reference
            item and the ones before it (by time, items older than it)

        Items come back in the order they are in the list, and there may be
        fewer than asked for if they don't fit in the response.

        ex.
            read_range 192.168.0.10 trend-log,1 log-buffer p 1 - - 10
            read_range 192.168.0.10 trend-log,1 log-buffer s 1200 - - -5
            read_range 192.168.0.10 trend-log,1 log-buffer t - 2023-10-18 10:00:00 -2

        See read-range-server.py for a device to try this with, or
        trend-log-server.py and trend-log-sqlite.py for devices with logs
        that record new values.
        """
        if _debug:
            SampleCmd._debug(
                "do_read_range %r %r %r",
                address,
                object_identifier,
                property_identifier,
                (_type, first, date, time, count),
            )

        try:
            property_value = await app.read_range(
                address,
                object_identifier,
                property_identifier,
                range_params=(_type, first, date, time, count),
            )
            if _debug:
                SampleCmd._debug("    - property_value: %r", property_value)
        except ErrorRejectAbortNack as err:
            if _debug:
                SampleCmd._debug("    - exception: %r", err)
            property_value = err

        if isinstance(property_value, AnyAtomic):
            if _debug:
                SampleCmd._debug("    - schedule objects")
            property_value = property_value.get_value()

        await self.response(str(property_value))


async def main() -> None:
    global app

    app = None
    try:
        parser = SimpleArgumentParser()
        args = parser.parse_args()
        if _debug:
            _log.debug("args: %r", args)

        # build a very small stack
        console = Console()
        cmd = SampleCmd()
        bind(console, cmd)

        # build an application
        app = Application.from_args(args)
        if _debug:
            _log.debug("app: %r", app)

        # wait until the user is done
        await console.fini.wait()

    except KeyboardInterrupt:
        if _debug:
            _log.debug("keyboard interrupt")
    finally:
        if app:
            app.close()


if __name__ == "__main__":
    asyncio.run(main())
