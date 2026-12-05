"""
Simple example with a custom application that prints the content of
I-Am requests before continuing with normal processing.
"""

import asyncio
import sys
from typing import Callable

from bacpypes3.apdu import IAmRequest
from bacpypes3.app import Application
from bacpypes3.argparse import SimpleArgumentParser
from bacpypes3.debugging import ModuleLogger, bacpypes_debugging

# some debugging
_debug = 0
_log = ModuleLogger(globals())


@bacpypes_debugging
class CustomApplication(Application):
    _debug: Callable[..., None]

    async def do_IAmRequest(self, apdu: IAmRequest) -> None:
        """Print the content of the I-Am request then continue."""
        if _debug:
            CustomApplication._debug("do_IAmRequest %r", apdu)

        print(f"I-Am from {apdu.pduSource}:")
        apdu.debug_contents(file=sys.stdout)

        # continue with normal processing
        await super().do_IAmRequest(apdu)


async def main() -> None:
    app = None
    try:
        args = SimpleArgumentParser().parse_args()
        if _debug:
            _log.debug("args: %r", args)

        # build an application
        app = CustomApplication.from_args(args)
        if _debug:
            _log.debug("app: %r", app)

        # like running forever
        await asyncio.Future()

    finally:
        if app:
            app.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        if _debug:
            _log.debug("keyboard interrupt")
