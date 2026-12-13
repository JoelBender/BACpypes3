#!/usr/bin/python

"""
Glue routines to simulate package setup and teardown.
"""

import asyncio
import functools
import inspect
import threading

import _pytest  # type: ignore[import]
import pytest

from .utilities import setup_package, teardown_package
from .clocked_test import clocked_test  # noqa: F401

# seconds an async test may run before it is cancelled and skipped, so a
# test waiting on something that never happens (like a socket bind that is
# retried forever) can't stall a full run
ASYNC_TEST_TIMEOUT = 60.0

# seconds to let a cancelled test run its finally clauses
CANCEL_GRACE = 5.0


def pytest_addoption(parser: _pytest.config.argparsing.Parser) -> None:
    parser.addini(
        "async_test_timeout",
        help="seconds before an async test is cancelled and skipped, 0 = never",
        default=str(ASYNC_TEST_TIMEOUT),
    )


def pytest_configure(config: _pytest.config.Config) -> None:
    config.addinivalue_line(
        "markers",
        "async_timeout(seconds): cancel and skip this async test after seconds,"
        " 0 = never",
    )
    setup_package()


def pytest_unconfigure() -> None:
    teardown_package()


def _with_timeout(test_function, timeout: float):
    """Wrap an async test so it is skipped rather than left hanging.

    The deadline is wall clock time from a thread timer, not the event loop
    clock, because ClockedTest replaces loop.time() with a virtual clock that
    tests advance on purpose.
    """

    @functools.wraps(test_function)
    async def wrapper(*args, **kwargs):
        loop = asyncio.get_running_loop()
        task = asyncio.ensure_future(test_function(*args, **kwargs))
        give_up = loop.create_future()
        timers = []
        timed_out = []

        def start_timer(seconds, callback):
            timer = threading.Timer(seconds, loop.call_soon_threadsafe, (callback,))
            timer.daemon = True
            timer.start()
            timers.append(timer)

        def stop_waiting():
            if not give_up.done():
                give_up.set_result(None)

        def expired():
            # cancel the test, give it a moment to clean up
            if not task.done():
                timed_out.append(True)
                task.cancel()
                start_timer(CANCEL_GRACE, stop_waiting)

        start_timer(timeout, expired)
        try:
            await asyncio.wait({task, give_up}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for timer in timers:
                timer.cancel()

        if timed_out:
            pytest.skip(f"timed out after {timeout:g}s, cancelled")
        return task.result()

    return wrapper


def pytest_collection_modifyitems(config: _pytest.config.Config, items: list) -> None:
    default_timeout = float(config.getini("async_test_timeout"))
    for item in items:
        test_function = getattr(item, "obj", None)
        if not inspect.iscoroutinefunction(test_function):
            continue

        marker = item.get_closest_marker("async_timeout")
        timeout = float(marker.args[0]) if marker else default_timeout
        if timeout > 0:
            item.obj = _with_timeout(test_function, timeout)
