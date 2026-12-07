"""
ReadRange Server
================

A small device with a Trend Log object whose log buffer is filled in at
startup, for trying out ReadRange requests, see read-range-console.py.

The buffer has --records log records one minute apart ending now.  Pass a
--total-record-count larger than --records to make it look like the buffer
has wrapped around (the oldest record has sequence number
total-record-count - records + 1).

    python read-range-server.py --address 127.0.0.1/24 --instance 1000
    python read-range-server.py --records 500 --total-record-count 1200 --debug

The Trend Log does not record new values.
"""

import asyncio
from datetime import datetime, timedelta

from bacpypes3.app import Application
from bacpypes3.argparse import SimpleArgumentParser
from bacpypes3.basetypes import DateTime, LogRecord, LogRecordLogDatum, StatusFlags
from bacpypes3.constructeddata import ListOf
from bacpypes3.debugging import ModuleLogger
from bacpypes3.object import TrendLogObject

# some debugging
_debug = 0
_log = ModuleLogger(globals())


def build_log_buffer(records: int) -> ListOf(LogRecord):
    """A ramp of real values, one record a minute, the newest one now."""
    now = datetime.now().replace(second=0, microsecond=0)
    return ListOf(LogRecord)(
        [
            LogRecord(
                timestamp=DateTime(now - timedelta(minutes=records - 1 - i)),
                logDatum=LogRecordLogDatum(realValue=float(i)),
                statusFlags=StatusFlags([0, 0, 0, 0]),
            )
            for i in range(records)
        ]
    )


async def main() -> None:
    app = None
    try:
        parser = SimpleArgumentParser()
        parser.add_argument(
            "--records", type=int, default=10, help="number of log records"
        )
        parser.add_argument(
            "--total-record-count",
            type=int,
            default=None,
            help="total records collected, defaults to --records",
        )
        args = parser.parse_args()
        if _debug:
            _log.debug("args: %r", args)

        # build an application
        app = Application.from_args(args)
        if _debug:
            _log.debug("app: %r", app)

        log_buffer = build_log_buffer(args.records)
        total_record_count = args.total_record_count or args.records

        trend_log = TrendLogObject(
            objectIdentifier=("trend-log", 1),
            objectName="TL1",
            enable=True,
            stopWhenFull=False,
            bufferSize=args.records,
            logBuffer=log_buffer,
            recordCount=args.records,
            totalRecordCount=total_record_count,
            statusFlags=StatusFlags([0, 0, 0, 0]),
        )
        app.add_object(trend_log)

        print(f"device: {app.device_object.objectIdentifier}")
        print(
            f"trend-log,1 log-buffer: {args.records} records, sequence numbers "
            f"{total_record_count - args.records + 1} to {total_record_count}"
        )

        # run forever
        await asyncio.Future()

    except KeyboardInterrupt:
        if _debug:
            _log.debug("keyboard interrupt")
    finally:
        if app:
            app.close()


if __name__ == "__main__":
    asyncio.run(main())
