"""
Endpoint retry example.

The IPv4 and IPv6 datagram servers bind their sockets in tasks that retry
when the bind fails, for example the interface is not up yet during boot or
the previous process hasn't released the port.  By default they keep trying
forever, report the first failure on stderr, and `await app.ready()` simply
waits.

With a non-zero retry count (`--endpoint-retry-count N`, the
BACPYPES_ENDPOINT_RETRY_COUNT environment variable, or the
`endpoint_retry_count` setting) the server gives up after N failed attempts
and `await app.ready()` raises the OSError.  This sample uses that to back
off, close the application, and build a new one.

    $ python3 endpoint-retry.py --address 10.0.1.71/24 \
        --endpoint-retry-count 3 --endpoint-retry-interval 0.5 \
        --restart-delay 5

On Linux the unicast socket is exclusive unless `--reuse-port` is given, so
a port that is still in use is an error; with `--reuse-port` the second
process binds successfully and the kernel splits the unicast traffic
between them.
"""

import asyncio
import sys

from bacpypes3.debugging import ModuleLogger
from bacpypes3.argparse import SimpleArgumentParser
from bacpypes3.settings import settings
from bacpypes3.app import Application

# some debugging
_debug = 0
_log = ModuleLogger(globals())


async def main() -> None:
    app = None
    try:
        parser = SimpleArgumentParser()
        parser.add_argument(
            "--restart-delay",
            type=float,
            help="seconds to wait before building a new application",
            default=5.0,
        )
        args = parser.parse_args()
        if _debug:
            _log.debug("args: %r", args)

        # give up on a socket after a few attempts unless told otherwise
        if args.endpoint_retry_count is None and not settings.endpoint_retry_count:
            settings.endpoint_retry_count = 3

        while True:
            # build an application
            app = Application.from_args(args)
            if _debug:
                _log.debug("app: %r", app)

            # wait for the sockets to be bound
            try:
                await app.ready()
                break
            except OSError as err:
                sys.stderr.write(
                    f"socket error: {err}, restarting in {args.restart_delay}s\n"
                )
                app.close()
                app = None
                await asyncio.sleep(args.restart_delay)

        sys.stderr.write("ready\n")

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
