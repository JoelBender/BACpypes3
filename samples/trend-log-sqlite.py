"""
Trend Log Server with SQLite
============================

The same device as trend-log-server.py, an Analog Value object that ramps up
and down and two Trend Log objects that record it, but the records are kept
in an SQLite database (the SQLiteLogBuffer store) instead of in memory.

Each log has its own table in the database, named after the object
(trendLog_1 and trendLog_2), along with its counters.  Stop the application
and start it again: the records are still there, the record numbering
continues, and each log has a log-interrupted record where it restarted.

    python trend-log-sqlite.py --address 127.0.0.1/24 --instance 1000
    python trend-log-sqlite.py --database /tmp/ramp.db

Read the logs with ReadRange, for example with read-range-console.py:

    python read-range-console.py --address 127.0.0.2/24 --instance 1001
    > read_range 127.0.0.1 trend-log,1 log-buffer p 1 - - 10
    > read_range 127.0.0.1 trend-log,2 log-buffer t - 2026-12-14 09:00:00 5
"""

from __future__ import annotations

import asyncio

from bacpypes3.app import Application
from bacpypes3.argparse import SimpleArgumentParser
from bacpypes3.basetypes import DeviceObjectPropertyReference, EventState, LoggingType
from bacpypes3.debugging import ModuleLogger
from bacpypes3.local.analog import AnalogValueObject
from bacpypes3.local.logbuffer import SQLiteLogBuffer
from bacpypes3.local.trendlog import TrendLogObject

# some debugging
_debug = 0
_log = ModuleLogger(globals())


async def ramp(av: AnalogValueObject, low: float, high: float) -> None:
    """Ramp the present value up a degree a second, then back down."""
    value, step = low, 1.0
    while True:
        av.presentValue = value
        await asyncio.sleep(1.0)
        if not (low <= value + step <= high):
            step = -step
        value += step


async def main() -> None:
    app = None
    trend_logs = []
    try:
        parser = SimpleArgumentParser()
        parser.add_argument(
            "--database", type=str, default="trendlog.db", help="SQLite database file"
        )
        parser.add_argument(
            "--interval", type=float, default=10.0, help="polling interval, seconds"
        )
        parser.add_argument(
            "--buffer-size", type=int, default=10000, help="records in each log"
        )
        args = parser.parse_args()
        if _debug:
            _log.debug("args: %r", args)

        # build an application
        app = Application.from_args(args)
        if _debug:
            _log.debug("app: %r", app)

        av = AnalogValueObject(
            objectIdentifier=("analog-value", 1),
            objectName="Ramp",
            presentValue=70.0,
            statusFlags=[0, 0, 0, 0],
            eventState=EventState.normal,
            outOfService=False,
            units="degreesFahrenheit",
            covIncrement=2.0,
        )
        app.add_object(av)

        source = DeviceObjectPropertyReference(
            objectIdentifier=av.objectIdentifier, propertyIdentifier="present-value"
        )

        polled = TrendLogObject(
            log_buffer=SQLiteLogBuffer(args.database),
            objectIdentifier=("trend-log", 1),
            objectName="Ramp Polled",
            enable=True,
            bufferSize=args.buffer_size,
            logDeviceObjectProperty=source,
            loggingType=LoggingType.polled,
            logInterval=int(args.interval * 100),
        )
        app.add_object(polled)
        trend_logs.append(polled)

        cov = TrendLogObject(
            log_buffer=SQLiteLogBuffer(args.database),
            objectIdentifier=("trend-log", 2),
            objectName="Ramp COV",
            enable=True,
            bufferSize=args.buffer_size,
            logDeviceObjectProperty=source,
            loggingType=LoggingType.cov,
        )
        app.add_object(cov)
        trend_logs.append(cov)

        print(f"device: {app.device_object.objectIdentifier}")
        print(f"database: {args.database}")
        for trend_log in trend_logs:
            print(
                f"{trend_log.objectIdentifier}: {trend_log.recordCount} records, "
                f"total record count {trend_log.totalRecordCount}"
            )

        await ramp(av, 70.0, 80.0)

    except (KeyboardInterrupt, asyncio.CancelledError):
        if _debug:
            _log.debug("keyboard interrupt")
    finally:
        if app:
            # stop logging and close the database
            for trend_log in trend_logs:
                app.delete_object(trend_log)
            app.close()


if __name__ == "__main__":
    asyncio.run(main())
