"""
Trend Log Object
================

A local Trend Log object (Clause 12.25) that collects records from a local
or remote object property by polling, by COV, or when triggered, and keeps
them in a log buffer store (see logbuffer.py).  The records are numbered by
Total_Record_Count, which wraps from 4294967295 back to 1, the way the
ReadRange service expects.

- Logging is active when Enable is TRUE and the current time is inside the
  Start_Time to Stop_Time window (a time with any wildcard values is
  ignored).  Each change between active and inactive adds a log-status
  record with the log-disabled flag set or clear, and the window edges are
  enforced by timers.
- POLLED logging reads the property every Log_Interval hundredths of a
  second, aligned to local midnight plus Interval_Offset when Align_Intervals
  is TRUE.  The first sample is taken one interval after logging becomes
  active, never inline.  A Log_Interval of zero with POLLED logging is the
  original (before Logging_Type) way to ask for COV logging.
- COV logging watches a local property with a property monitor, or
  subscribes to a remote object with SubscribeCOV (confirmed notifications,
  a lifetime of twice COV_Resubscription_Interval, renewed every
  COV_Resubscription_Interval).  When no notification arrives for a whole
  interval the object Reliability becomes COMMUNICATION_FAILURE (so the
  Event_State is FAULT) and the subscription is started again.
  Client_COV_Increment (or the Cov_Increment of a local source) filters
  small changes of numeric values.
- Writing TRUE to Trigger takes one sample in any logging type, and Trigger
  goes back to FALSE when it is done.
- Writing zero to Record_Count purges the buffer, which then holds a single
  buffer-purged record.  Other values are rejected.
- When Stop_When_Full is TRUE logging stops (Enable is set to FALSE) when a
  data record fills the buffer, the log-disabled record that follows pushes
  out the oldest record.  Writing TRUE to Enable while the buffer is full
  fails with LOG_BUFFER_FULL.
- When a persistent store has saved counters the log continues the record
  numbering after a restart and adds a log-interrupted record.

TrendLogObjectIR adds BUFFER_READY intrinsic reporting.

Not supported yet: time-change records, SubscribeCOVProperty for properties
other than the ones a SubscribeCOV notification carries, and the Trend Log
Multiple object.
"""

from __future__ import annotations

import asyncio
import math
import time as _time_module
from typing import Any as _Any, Callable, List, Optional, Set, Tuple, Union

from ..debugging import bacpypes_debugging, ModuleLogger
from ..apdu import AbortPDU, AbortReason, ErrorRejectAbortNack, RejectPDU
from ..basetypes import (
    DateTime,
    DeviceObjectPropertyReference,
    ErrorCode,
    ErrorType,
    EventState,
    LoggingType,
    LogRecord,
    LogRecordLogDatum,
    LogStatus,
    PropertyIdentifier,
    Reliability,
    StatusFlags,
)
from ..constructeddata import Any, Array, ListOf
from ..errors import ExecutionError, PropertyError
from ..object import TrendLogObject as _TrendLogObject
from ..primitivedata import (
    BitString,
    Boolean,
    CharacterString,
    Double,
    Enumerated,
    Integer,
    Null,
    Real,
    TagList,
    Unsigned,
)
from ..vendor import get_vendor_info

from .object import Object as _Object
from .event import (
    INTRINSIC_REPORTING_DEFAULTED,
    BufferReadyEventAlgorithm,
    intrinsic_reporting_defaults,
)
from .logbuffer import LogBuffer, ListLogBuffer

# some debugging
_debug = 0
_log = ModuleLogger(globals())

# this is for sample applications
_vendor_id = 999

# record numbers go from 1 to 2**32 - 1
MAX_RECORD_NUMBER = 4294967295

# used when COV_Resubscription_Interval is not provided
DEFAULT_COV_RESUBSCRIPTION_INTERVAL = 300

# abort reasons that mean the device did not answer
_TIMEOUT_ABORT_REASONS = (
    AbortReason.tsmTimeout,
    AbortReason.applicationExceededReplyTime,
    AbortReason.serverTimeout,
    AbortReason.noResponse,
)

# the logged property did not arrive in the notification
_MISSING = object()


def _error_type(err: _Any) -> ErrorType:
    """
    Return an ErrorType for an error, reject, abort, execution error or
    exception, which is what a failure record contains.
    """
    if isinstance(err, ErrorType):
        return err

    error_type = getattr(err, "errorType", None)
    if error_type is not None:
        return ErrorType(
            errorClass=error_type.errorClass, errorCode=error_type.errorCode
        )

    error_class = getattr(err, "errorClass", None)
    error_code = getattr(err, "errorCode", None)
    if (error_class is not None) and (error_code is not None):
        return ErrorType(errorClass=error_class, errorCode=error_code)

    if isinstance(err, RejectPDU):
        return ErrorType(
            errorClass="communication",
            errorCode=_named_error_code(
                "reject", err.apduAbortRejectReason, "rejectOther"
            ),
        )
    if isinstance(err, AbortPDU):
        reason = err.apduAbortRejectReason
        if reason in _TIMEOUT_ABORT_REASONS:
            error_code = "timeout"
        else:
            error_code = _named_error_code("abort", reason, "abortOther")
        return ErrorType(errorClass="communication", errorCode=error_code)
    if isinstance(err, asyncio.TimeoutError):
        return ErrorType(errorClass="communication", errorCode="timeout")

    return ErrorType(errorClass="device", errorCode="other")


def _named_error_code(prefix: str, reason: _Any, default: str) -> str:
    """Map a reject or abort reason to the matching error code if there is one."""
    name = getattr(reason, "attr", None)
    if name:
        error_code = prefix + name[0].upper() + name[1:]
        try:
            ErrorCode(error_code)
            return error_code
        except (KeyError, ValueError, TypeError):
            pass
    return default


def log_datum(value: _Any) -> LogRecordLogDatum:
    """
    Return the LogRecordLogDatum choice that holds a value.  Errors become a
    failure, types that do not have their own choice become any-value.
    """
    if isinstance(value, LogRecordLogDatum):
        return value
    if isinstance(value, (ErrorType, ErrorRejectAbortNack, ExecutionError)):
        return LogRecordLogDatum(failure=_error_type(value))
    if isinstance(value, BaseException):
        return LogRecordLogDatum(failure=_error_type(value))
    if (value is None) or isinstance(value, Null):
        return LogRecordLogDatum(nullValue=Null(()))

    # check the subclasses before their base classes, Boolean before int
    # and Double before Real
    if isinstance(value, (bool, Boolean)):
        return LogRecordLogDatum(booleanValue=Boolean(bool(value)))
    if isinstance(value, Double):
        return LogRecordLogDatum(anyValue=_any_value(value))
    if isinstance(value, (Real, float)):
        return LogRecordLogDatum(realValue=Real(float(value)))
    if isinstance(value, Enumerated):
        return LogRecordLogDatum(enumeratedValue=Enumerated(int(value)))
    if isinstance(value, Unsigned):
        return LogRecordLogDatum(unsignedValue=Unsigned(int(value)))
    if isinstance(value, Integer):
        return LogRecordLogDatum(integerValue=Integer(int(value)))
    if isinstance(value, int):
        if value >= 0:
            return LogRecordLogDatum(unsignedValue=Unsigned(value))
        return LogRecordLogDatum(integerValue=Integer(value))
    if isinstance(value, BitString):
        return LogRecordLogDatum(bitstringValue=BitString(list(value)))
    if isinstance(value, str):
        value = CharacterString(value)

    try:
        return LogRecordLogDatum(anyValue=_any_value(value))
    except Exception as err:
        if _debug:
            _log.debug("    - not an element: %r", err)
        return LogRecordLogDatum(
            failure=ErrorType(errorClass="property", errorCode="datatypeNotSupported")
        )


def _any_value(value: _Any) -> Any:
    """Wrap an element in an Any."""
    if isinstance(value, Any):
        return value
    any_value = Any(TagList())
    any_value.cast_in(value)
    return any_value


def _datetime_seconds(value: Optional[DateTime]) -> Optional[float]:
    """
    Return a BACnetDateTime as seconds since the epoch, or None if it is
    missing or any part of the date or time other than the day of the week
    is a wildcard, in which case it is ignored (Clause 12.25.6).
    """
    if value is None:
        return None
    try:
        year, month, day, _ = value.date
        hour, minute, second, hundredth = value.time
    except (AttributeError, TypeError, ValueError):
        return None
    if 255 in (year, month, day, hour, minute, second, hundredth):
        return None
    if (month > 12) or (day > 31):
        return None
    try:
        return (
            _time_module.mktime(
                (year + 1900, month, day, hour, minute, second, 0, 0, -1)
            )
            + hundredth / 100.0
        )
    except (OverflowError, ValueError):
        return None


def _is_numeric(value: _Any) -> bool:
    """True for numbers that a COV increment applies to."""
    return isinstance(value, (int, float)) and not isinstance(
        value, (bool, Boolean, Enumerated)
    )


class _COVTimeout(Exception):
    """No notification arrived for a whole resubscription interval."""


@bacpypes_debugging
class TrendLogObject(_Object, _TrendLogObject):
    """
    A local trend log object.  The records are kept in the `log_buffer`
    store, which is a ListLogBuffer unless another one is provided.
    """

    _debug: Callable[..., None]

    # time source, seconds since the epoch, tests replace it to run with
    # the virtual clock of the event loop
    _time: Callable[[], float] = staticmethod(_time_module.time)

    # the store used when one is not provided
    _log_buffer_factory: Callable[[], LogBuffer] = ListLogBuffer

    _log_buffer: Optional[LogBuffer]
    _init_records: Optional[List[LogRecord]]
    _started: bool
    _active: bool
    _restored: bool
    _updating: bool
    _window_handle: Optional[asyncio.TimerHandle]
    _poll_handle: Optional[asyncio.TimerHandle]
    _poll_target: Optional[float]
    _tasks: Set[asyncio.Future]
    _cov_task: Optional[asyncio.Task]
    _cov_process_id: Optional[int]
    _cov_source: Optional[_Object]
    _source_monitors: List[Tuple[_Object, str, Callable[..., None]]]
    _last_value: _Any
    _last_flags: Optional[StatusFlags]

    def __init__(self, log_buffer: Optional[LogBuffer] = None, **kwargs) -> None:
        if _debug:
            TrendLogObject._debug("__init__ %r %r", log_buffer, kwargs)

        # the store is attached after the object identifier is known, the
        # logBuffer setter holds on to the initial records until then
        self._log_buffer = None
        self._init_records = None

        self._started = False
        self._active = False
        self._restored = False
        self._updating = False
        self._window_handle = None
        self._poll_handle = None
        self._poll_target = None
        self._tasks = set()
        self._cov_task = None
        self._cov_process_id = None
        self._cov_source = None
        self._source_monitors = []
        self._last_value = None
        self._last_flags = None

        # defaults for the required properties
        explicit_total = kwargs.get("totalRecordCount", None) is not None
        for attr, value in (
            ("enable", False),
            ("stopWhenFull", False),
            ("bufferSize", 1000),
            ("totalRecordCount", 0),
            ("loggingType", LoggingType.polled),
            ("eventState", EventState.normal),
            ("reliability", Reliability.noFaultDetected),
        ):
            if kwargs.get(attr, None) is None:
                kwargs[attr] = value
        kwargs.pop("recordCount", None)

        super().__init__(**kwargs)

        # attach the store and load the initial records
        store = log_buffer if log_buffer is not None else self._log_buffer_factory()
        store.bind(self)
        self._log_buffer = store

        init_records, self._init_records = self._init_records, None
        if init_records is not None:
            store.clear()
            store.extend(init_records)
            if not explicit_total:
                super().__setattr__("totalRecordCount", Unsigned(len(init_records)))
        else:
            # pick up where a persistent store left off
            state = store.load_state()
            if _debug:
                TrendLogObject._debug("    - state: %r", state)
            if state:
                if state.get("totalRecordCount") is not None:
                    self.totalRecordCount = state["totalRecordCount"]
                if state.get("lastNotifyRecord") is not None:
                    self.lastNotifyRecord = state["lastNotifyRecord"]
                self._restored = True

        self._trim()
        self._update_counts(self.totalRecordCount)

        # watch for configuration changes
        for attr, fn in (
            ("enable", self._enable_changed),
            ("startTime", self._window_changed),
            ("stopTime", self._window_changed),
            ("logInterval", self._acquisition_changed),
            ("loggingType", self._acquisition_changed),
            ("logDeviceObjectProperty", self._acquisition_changed),
            ("alignIntervals", self._acquisition_changed),
            ("intervalOffset", self._acquisition_changed),
            ("covResubscriptionInterval", self._acquisition_changed),
            ("clientCovIncrement", self._acquisition_changed),
            ("trigger", self._trigger_changed),
            ("recordCount", self._record_count_changed),
            ("bufferSize", self._buffer_size_changed),
            ("lastNotifyRecord", self._last_notify_record_changed),
        ):
            self._property_monitors[attr].append(fn)

    async def _post_init(self) -> None:
        if _debug:
            TrendLogObject._debug("_post_init")
        await super()._post_init()

        # the object might have been deleted already
        if self._app is None:
            return

        self._started = True
        now = self._time()
        self._active = self._compute_active(now)
        if _debug:
            TrendLogObject._debug("    - active: %r", self._active)

        if self._restored:
            self._add_status(log_interrupted=True)
        if self._active:
            self._start_acquisition()
        self._schedule_window(now)

    def _pre_delete(self) -> None:
        if _debug:
            TrendLogObject._debug("_pre_delete")
        super()._pre_delete()

        self._started = False
        self._cancel_window()
        self._stop_acquisition()
        for task in list(self._tasks):
            task.cancel()
        if self._log_buffer is not None:
            self._log_buffer.close()

    # -----

    @property
    def logBuffer(self) -> ListOf(LogRecord):  # type: ignore[valid-type]
        """Return a copy of the records, oldest first."""
        if _debug:
            TrendLogObject._debug("logBuffer(getter)")

        store = self._log_buffer
        if store is None:
            records = self._init_records or []
        else:
            records = store[:]
        return ListOf(LogRecord)(records)

    @logBuffer.setter
    def logBuffer(self, value: _Any) -> None:
        """
        Replace the records, used for the initial contents of the buffer
        (WriteProperty requests are rejected).
        """
        if _debug:
            TrendLogObject._debug("logBuffer(setter) %r", value)
        if value is None:
            return

        records = list(value)
        if self._log_buffer is None:
            self._init_records = records
            return

        self._log_buffer.clear()
        self._log_buffer.extend(records)
        self._trim()
        self._update_counts(self.totalRecordCount)

    @property
    def log_buffer(self) -> LogBuffer:
        """The store of the records."""
        assert self._log_buffer is not None
        return self._log_buffer

    async def write_property(  # type: ignore[override]
        self,
        attr: Union[int, str],
        value: _Any,
        index: Optional[int] = None,
        priority: Optional[int] = None,
    ) -> None:
        if _debug:
            TrendLogObject._debug(
                "write_property %r %r %r %r", attr, value, index, priority
            )
        if isinstance(attr, int):
            attr = self._property_identifier_class(attr).attr

        if attr == "logBuffer":
            raise PropertyError("writeAccessDenied")

        if attr == "recordCount":
            if index is not None:
                raise PropertyError("propertyIsNotAnArray")
            if value != 0:
                raise PropertyError("valueOutOfRange")

            # zero always purges, even when the buffer is already empty
            self.purge()
            return

        if attr == "enable" and value and (not self.enable) and self._is_full():
            if self.stopWhenFull:
                raise ExecutionError("object", "logBufferFull")

        await super().write_property(attr, value, index, priority)

    # -----

    def purge(self) -> None:
        """Delete all of the records, the buffer then has a buffer-purged record."""
        if _debug:
            TrendLogObject._debug("purge")

        self.log_buffer.clear()
        self._add_status(buffer_purged=True)

        # the records that were not reported are gone, so the count of
        # records for the next BUFFER_READY notification starts over
        if getattr(self, "lastNotifyRecord", None) is not None:
            self.lastNotifyRecord = self.totalRecordCount

    def record(
        self, value: _Any, status_flags: Optional[StatusFlags] = None
    ) -> Optional[LogRecord]:
        """
        Add a record with a value provided by the application, which is how a
        log without a Log_Device_Object_Property gets data.  Nothing is
        recorded when logging is not active.
        """
        if _debug:
            TrendLogObject._debug("record %r %r", value, status_flags)
        if not self._active:
            return None
        return self._record_value(value, status_flags)

    def _now(self) -> DateTime:
        return DateTime.now(self._time())

    def _is_full(self) -> bool:
        buffer_size = self.bufferSize
        return bool(buffer_size) and (len(self.log_buffer) >= buffer_size)

    def _trim(self) -> None:
        """Drop the oldest records that do not fit in the buffer."""
        buffer_size = self.bufferSize
        if buffer_size:
            excess = len(self.log_buffer) - buffer_size
            if excess > 0:
                self.log_buffer.drop_oldest(excess)

    def _update_counts(self, total_record_count: int) -> None:
        """
        Change the counters to match the buffer, the property monitors are
        told about the changes.
        """
        self._updating = True
        try:
            self.recordCount = len(self.log_buffer)
            self.totalRecordCount = total_record_count
            self._update_records_since_notification()
        finally:
            self._updating = False

    def _update_records_since_notification(self) -> None:
        if getattr(self, "recordsSinceNotification", None) is None:
            return
        self.recordsSinceNotification = (
            (self.totalRecordCount or 0) - (self.lastNotifyRecord or 0)
        ) % MAX_RECORD_NUMBER

    def _save_state(self) -> None:
        self.log_buffer.save_state(
            totalRecordCount=self.totalRecordCount,
            lastNotifyRecord=getattr(self, "lastNotifyRecord", None),
        )

    def _add_record(
        self, datum: LogRecordLogDatum, status_flags: Optional[StatusFlags] = None
    ) -> LogRecord:
        """Add a record to the buffer and update the counters."""
        if _debug:
            TrendLogObject._debug("_add_record %r %r", datum, status_flags)

        record = LogRecord(
            timestamp=self._now(),
            logDatum=datum,
            statusFlags=status_flags,
        )
        self.log_buffer.append(record)
        self._trim()

        # record numbers wrap from 2**32 - 1 back to 1
        total_record_count = (self.totalRecordCount or 0) % MAX_RECORD_NUMBER + 1
        self._update_counts(total_record_count)
        self._save_state()

        # a data record that fills the buffer stops logging
        if (
            (datum.logStatus is None)
            and self.stopWhenFull
            and self.enable
            and self._is_full()
        ):
            if _debug:
                TrendLogObject._debug("    - buffer full, stop logging")
            self.enable = False

        return record

    def _add_status(
        self,
        log_disabled: Optional[bool] = None,
        buffer_purged: bool = False,
        log_interrupted: bool = False,
    ) -> LogRecord:
        if log_disabled is None:
            log_disabled = not self._active
        return self._add_record(
            LogRecordLogDatum(
                logStatus=LogStatus(
                    [int(log_disabled), int(buffer_purged), int(log_interrupted)]
                )
            )
        )

    def _record_value(
        self, value: _Any, status_flags: Optional[StatusFlags] = None
    ) -> LogRecord:
        if not isinstance(
            value, (ErrorType, ErrorRejectAbortNack, BaseException, LogRecordLogDatum)
        ):
            self._last_value = value
        if status_flags is not None:
            status_flags = StatusFlags(list(status_flags))
            self._last_flags = status_flags
        return self._add_record(log_datum(value), status_flags)

    # -----

    def _compute_active(self, now: float) -> bool:
        if not self.enable:
            return False
        start = _datetime_seconds(self.startTime)
        if (start is not None) and (now < start):
            return False
        stop = _datetime_seconds(self.stopTime)
        if (stop is not None) and (now >= stop):
            return False
        return True

    def _cancel_window(self) -> None:
        if self._window_handle:
            self._window_handle.cancel()
            self._window_handle = None

    def _schedule_window(self, now: float) -> None:
        """Set a timer for the next start or stop time."""
        self._cancel_window()
        if not self.enable:
            return

        edges = [
            edge
            for edge in (
                _datetime_seconds(self.startTime),
                _datetime_seconds(self.stopTime),
            )
            if (edge is not None) and (edge > now)
        ]
        if not edges:
            return

        delay = min(edges) - now
        if _debug:
            TrendLogObject._debug("    - window timer: %r", delay)
        self._window_handle = asyncio.get_event_loop().call_later(delay, self._evaluate)

    def _evaluate(self) -> None:
        """Check if logging should be active and change it if necessary."""
        if _debug:
            TrendLogObject._debug("_evaluate")
        self._window_handle = None
        if not self._started:
            return

        now = self._time()
        active = self._compute_active(now)
        if active != self._active:
            if _debug:
                TrendLogObject._debug("    - active: %r", active)
            self._active = active
            if active:
                self._add_status(log_disabled=False)
                self._start_acquisition()
            else:
                self._stop_acquisition()
                self._add_status(log_disabled=True)

        self._schedule_window(now)

    def _enable_changed(self, old_value: _Any, new_value: _Any) -> None:
        if _debug:
            TrendLogObject._debug("_enable_changed %r %r", old_value, new_value)
        self._evaluate()

    def _window_changed(self, old_value: _Any, new_value: _Any) -> None:
        if _debug:
            TrendLogObject._debug("_window_changed %r %r", old_value, new_value)
        self._evaluate()

    def _acquisition_changed(self, old_value: _Any, new_value: _Any) -> None:
        if _debug:
            TrendLogObject._debug("_acquisition_changed %r %r", old_value, new_value)
        if self._started and self._active:
            self._stop_acquisition()
            self._start_acquisition()

    def _trigger_changed(self, old_value: _Any, new_value: _Any) -> None:
        if _debug:
            TrendLogObject._debug("_trigger_changed %r %r", old_value, new_value)
        if (not new_value) or (not self._started):
            return
        self._start_task(self._triggered_sample())

    def _record_count_changed(self, old_value: _Any, new_value: _Any) -> None:
        if _debug:
            TrendLogObject._debug("_record_count_changed %r %r", old_value, new_value)
        if self._updating:
            return
        if new_value == 0:
            self.purge()
        else:
            # the record count follows the buffer
            self._update_counts(self.totalRecordCount)

    def _buffer_size_changed(self, old_value: _Any, new_value: _Any) -> None:
        if _debug:
            TrendLogObject._debug("_buffer_size_changed %r %r", old_value, new_value)
        self._trim()
        self._update_counts(self.totalRecordCount)
        if self.stopWhenFull and self.enable and self._is_full():
            self.enable = False

    def _last_notify_record_changed(self, old_value: _Any, new_value: _Any) -> None:
        if _debug:
            TrendLogObject._debug(
                "_last_notify_record_changed %r %r", old_value, new_value
            )
        self._update_records_since_notification()
        if self._log_buffer is not None:
            self._save_state()

    # -----

    def _start_task(self, coro) -> asyncio.Future:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _mode(self) -> str:
        """Return 'polled', 'cov', or 'triggered'."""
        logging_type = self.loggingType
        if logging_type == LoggingType.triggered:
            return "triggered"
        if logging_type == LoggingType.cov:
            return "cov"
        if not self.logInterval:
            return "cov"
        return "polled"

    def _is_local(self, source: DeviceObjectPropertyReference) -> bool:
        device_identifier = source.deviceIdentifier
        if device_identifier is None:
            return True
        device_object = self._app.device_object if self._app else None
        return (device_object is not None) and (
            device_identifier == device_object.objectIdentifier
        )

    def _start_acquisition(self) -> None:
        if _debug:
            TrendLogObject._debug("_start_acquisition")
        if self._app is None:
            return

        source = self.logDeviceObjectProperty
        if source is None:
            if _debug:
                TrendLogObject._debug("    - no source")
            return

        mode = self._mode()
        if _debug:
            TrendLogObject._debug("    - mode: %r", mode)
        if mode == "polled":
            self._schedule_poll(first=True)
        elif mode == "cov":
            if self._is_local(source):
                self._bind_local_cov(source)
            else:
                self._cov_task = asyncio.ensure_future(self._remote_cov(source))

    def _stop_acquisition(self) -> None:
        if _debug:
            TrendLogObject._debug("_stop_acquisition")

        if self._poll_handle:
            self._poll_handle.cancel()
            self._poll_handle = None
        self._poll_target = None

        if self._cov_task:
            self._cov_task.cancel()
            self._cov_task = None

        for obj, attr, fn in self._source_monitors:
            try:
                obj._property_monitors[attr].remove(fn)
            except ValueError:
                pass
        self._source_monitors = []
        self._cov_source = None

        # samples still in progress are not recorded
        for task in list(self._tasks):
            task.cancel()

    # -----

    def _schedule_poll(self, first: bool = False) -> None:
        interval = (self.logInterval or 0) / 100.0
        if interval <= 0:
            return

        now = self._time()
        previous = None if first else self._poll_target
        if self.alignIntervals:
            target = self._next_aligned(now, interval, previous)
        elif previous is None:
            target = now + interval
        else:
            target = previous + interval
            if target <= now:
                target = now + interval
        self._poll_target = target
        if _debug:
            TrendLogObject._debug("    - next poll in %r", target - now)

        if self._poll_handle:
            self._poll_handle.cancel()
        self._poll_handle = asyncio.get_event_loop().call_later(
            max(target - now, 0.0), self._poll_fire
        )

    def _next_aligned(
        self, now: float, interval: float, previous: Optional[float]
    ) -> float:
        """
        The next multiple of the interval after local midnight plus the
        interval offset.
        """
        base = now if previous is None else max(now, previous)
        local = _time_module.localtime(base)
        midnight = (
            base
            - (local.tm_hour * 3600 + local.tm_min * 60 + local.tm_sec)
            - (base % 1)
        )
        offset = (self.intervalOffset or 0) / 100.0
        periods = math.floor((base - midnight - offset) / interval + 1e-9) + 1
        return midnight + offset + periods * interval

    def _poll_fire(self) -> None:
        if _debug:
            TrendLogObject._debug("_poll_fire")
        self._poll_handle = None
        if not (self._started and self._active):
            return
        self._start_task(self._sample())
        self._schedule_poll()

    async def _sample(self) -> None:
        source = self.logDeviceObjectProperty
        if source is None:
            return
        value, status_flags = await self._read_source(source)
        if _debug:
            TrendLogObject._debug("    - sample: %r %r", value, status_flags)
        if self._started and self._active:
            self._record_value(value, status_flags)

    async def _triggered_sample(self) -> None:
        try:
            if self._active:
                await self._sample()
        finally:
            self.trigger = False

    async def _read_source(
        self, source: DeviceObjectPropertyReference
    ) -> Tuple[_Any, Optional[StatusFlags]]:
        """Read the value of the property, an error is returned as an ErrorType."""
        object_identifier = source.objectIdentifier
        property_identifier = source.propertyIdentifier
        array_index = source.propertyArrayIndex

        if self._is_local(source):
            obj = self._app.get_object_id(object_identifier)
            if obj is None:
                return (
                    ErrorType(errorClass="object", errorCode="unknownObject"),
                    None,
                )
            try:
                value = await obj.read_property(property_identifier, array_index)
            except ExecutionError as err:
                return _error_type(err), None
            except (AttributeError, KeyError, IndexError):
                return (
                    ErrorType(errorClass="property", errorCode="unknownProperty"),
                    None,
                )
            return value, self._source_flags(obj)

        address = await self._device_address(source.deviceIdentifier)
        if address is None:
            return ErrorType(errorClass="communication", errorCode="timeout"), None
        try:
            value = await self._app.read_property(
                address, object_identifier, property_identifier, array_index
            )
        except ErrorRejectAbortNack as err:
            value = err
        except asyncio.CancelledError:
            raise
        except Exception as err:
            if _debug:
                TrendLogObject._debug("    - exception: %r", err)
            return _error_type(err), None
        if isinstance(value, ErrorRejectAbortNack):
            return _error_type(value), None
        return value, None

    def _source_flags(self, obj: _Object) -> Optional[StatusFlags]:
        if "statusFlags" not in obj._elements:
            return None
        return getattr(obj, "statusFlags", None)

    async def _device_address(self, device_identifier):
        """Find the address of a device by its instance number."""
        instance = device_identifier[1]
        device_info = self._app.device_info_cache.instance_cache.get(instance)
        if device_info and device_info.device_address:
            return device_info.device_address

        i_ams = await self._app.who_is(instance, instance)
        if _debug:
            TrendLogObject._debug("    - i_ams: %r", i_ams)
        if i_ams:
            return i_ams[0].pduSource
        return None

    # -----

    def _cov_increment(self) -> Optional[float]:
        client_cov_increment = self.clientCovIncrement
        if (client_cov_increment is not None) and (
            client_cov_increment.realIncrement is not None
        ):
            return float(client_cov_increment.realIncrement)
        if self._cov_source is not None:
            cov_increment = getattr(self._cov_source, "covIncrement", None)
            if cov_increment is not None:
                return float(cov_increment)
        return None

    def _cov_significant(self, value: _Any) -> bool:
        """True if the change is at least the COV increment."""
        increment = self._cov_increment()
        last_value = self._last_value
        if (
            increment
            and (last_value is not None)
            and _is_numeric(value)
            and _is_numeric(last_value)
        ):
            return abs(value - last_value) >= increment
        return True

    def _bind_local_cov(self, source: DeviceObjectPropertyReference) -> None:
        obj = self._app.get_object_id(source.objectIdentifier)
        if obj is None:
            self._record_value(
                ErrorType(errorClass="object", errorCode="unknownObject")
            )
            return

        attr = obj._property_identifier_class(source.propertyIdentifier).attr
        if attr not in obj._elements:
            self._record_value(
                ErrorType(errorClass="property", errorCode="unknownProperty")
            )
            return

        # changes are compared to the value when logging started
        self._cov_source = obj
        self._last_value = self._index_value(getattr(obj, attr), source)
        self._last_flags = self._source_flags(obj)

        monitors = [(obj, attr, self._local_value_changed)]
        for status_attr in ("statusFlags", "eventState", "reliability", "outOfService"):
            if (status_attr != attr) and (status_attr in obj._elements):
                monitors.append((obj, status_attr, self._local_status_changed))
        for obj, attr, fn in monitors:
            obj._property_monitors[attr].append(fn)
        self._source_monitors = monitors

    def _index_value(self, value: _Any, source: DeviceObjectPropertyReference) -> _Any:
        array_index = source.propertyArrayIndex
        if (array_index is None) or (value is None):
            return value
        try:
            if array_index == 0:
                return Unsigned(len(value))
            return value[array_index - 1]
        except (IndexError, TypeError):
            return ErrorType(errorClass="property", errorCode="invalidArrayIndex")

    def _local_value_changed(self, old_value: _Any, new_value: _Any) -> None:
        if _debug:
            TrendLogObject._debug("_local_value_changed %r %r", old_value, new_value)
        if not (self._started and self._active and self._cov_source):
            return
        source = self.logDeviceObjectProperty
        value = self._index_value(new_value, source)
        if not self._cov_significant(value):
            if _debug:
                TrendLogObject._debug("    - not significant")
            return
        self._record_value(value, self._source_flags(self._cov_source))

    def _local_status_changed(self, old_value: _Any, new_value: _Any) -> None:
        if _debug:
            TrendLogObject._debug("_local_status_changed %r %r", old_value, new_value)
        if not (self._started and self._active and self._cov_source):
            return
        status_flags = self._source_flags(self._cov_source)
        if (status_flags is None) or (status_flags == self._last_flags):
            return
        source = self.logDeviceObjectProperty
        value = self._index_value(
            getattr(
                self._cov_source,
                self._cov_source._property_identifier_class(
                    source.propertyIdentifier
                ).attr,
            ),
            source,
        )
        self._record_value(value, status_flags)

    # -----

    def _set_fault(self, fault: bool) -> None:
        """
        Change the reliability, the event algorithm of an intrinsic reporting
        object changes the event state, otherwise it follows the reliability.
        """
        reliability = (
            Reliability.communicationFailure if fault else Reliability.noFaultDetected
        )
        if self.reliability != reliability:
            if _debug:
                TrendLogObject._debug("    - reliability: %r", reliability)
            self.reliability = reliability
        if self._event_algorithm is None:
            event_state = EventState.fault if fault else EventState.normal
            if self.eventState != event_state:
                self.eventState = event_state

    def _cov_failure(self, error_type: ErrorType) -> None:
        if _debug:
            TrendLogObject._debug("_cov_failure %r", error_type)
        self._set_fault(True)
        if self._started and self._active:
            self._record_value(error_type)

    async def _remote_cov(self, source: DeviceObjectPropertyReference) -> None:
        """
        Subscribe to the remote object and record the notifications, a whole
        interval without one is a failure and the subscription starts over.
        """
        if _debug:
            TrendLogObject._debug("_remote_cov %r", source)
        loop = asyncio.get_running_loop()

        while True:
            interval = float(
                self.covResubscriptionInterval or DEFAULT_COV_RESUBSCRIPTION_INTERVAL
            )
            address = await self._device_address(source.deviceIdentifier)
            if address is None:
                self._cov_failure(
                    ErrorType(errorClass="communication", errorCode="timeout")
                )
                await asyncio.sleep(interval)
                continue

            scm = self._app.change_of_value(
                address,
                source.objectIdentifier,
                subscriber_process_identifier=self._cov_process_id,
                issue_confirmed_notifications=True,
                lifetime=int(2 * interval),
                refresh=interval,
            )
            self._cov_process_id = scm.subscriber_process_identifier

            window_end = loop.time() + interval
            try:
                async with scm:
                    notified = False
                    while True:
                        timeout = window_end - loop.time()
                        try:
                            if timeout <= 0:
                                raise asyncio.TimeoutError()
                            item = await asyncio.wait_for(scm.get(), timeout)
                        except asyncio.TimeoutError:
                            if not notified:
                                # the subscription is still renewed, only
                                # start over if that has stopped working
                                if self._subscription_broken(scm):
                                    raise _COVTimeout()
                                self._cov_failure(
                                    ErrorType(
                                        errorClass="communication",
                                        errorCode="timeout",
                                    )
                                )
                            notified = False
                            window_end += interval
                            continue

                        notified = True
                        items = [item]
                        while not scm.queue.empty():
                            items.append(scm.queue.get_nowait())
                        self._cov_notification(source, items)

            except asyncio.CancelledError:
                raise
            except _COVTimeout:
                if _debug:
                    TrendLogObject._debug("    - no notification")
                self._cov_failure(
                    ErrorType(errorClass="communication", errorCode="timeout")
                )
            except ErrorRejectAbortNack as err:
                if _debug:
                    TrendLogObject._debug("    - subscription failed: %r", err)
                self._cov_failure(_error_type(err))
                await asyncio.sleep(interval)
            except Exception as err:
                if _debug:
                    TrendLogObject._debug("    - exception: %r", err)
                self._cov_failure(_error_type(err))
                await asyncio.sleep(interval)

    @staticmethod
    def _subscription_broken(scm) -> bool:
        """True when the subscription context is no longer renewing."""
        task = scm.refresh_subscription_task
        if task is not None and task.done():
            if task.cancelled() or (task.exception() is not None):
                return True
        handle = scm.refresh_subscription_handle
        return (handle is None) or handle.cancelled()

    def _cov_notification(self, source: DeviceObjectPropertyReference, items) -> None:
        """The values from a COV notification have arrived."""
        if _debug:
            TrendLogObject._debug("_cov_notification %r", items)
        self._set_fault(False)

        value: _Any = _MISSING
        status_flags: Optional[StatusFlags] = None
        for item in items:
            if item.propertyIdentifier == source.propertyIdentifier:
                value = self._notification_value(source, item)
            elif item.propertyIdentifier == PropertyIdentifier.statusFlags:
                try:
                    status_flags = item.propertyValue.cast_out(StatusFlags)
                except Exception:
                    status_flags = None

        if not (self._started and self._active):
            return

        if value is _MISSING:
            # only the status flags changed
            if (
                (status_flags is None)
                or (status_flags == self._last_flags)
                or (self._last_value is None)
            ):
                return
            value = self._last_value
        elif not self._cov_significant(value):
            if (status_flags is None) or (status_flags == self._last_flags):
                return
        self._record_value(value, status_flags)

    def _notification_value(self, source: DeviceObjectPropertyReference, item) -> _Any:
        """Cast the value out of the notification, or leave it as an Any."""
        object_class = get_vendor_info(0).get_object_class(source.objectIdentifier[0])
        property_type = (
            object_class.get_property_type(item.propertyIdentifier)
            if object_class
            else None
        )
        if property_type is None:
            return item.propertyValue
        if issubclass(property_type, Array) and (source.propertyArrayIndex is not None):
            if source.propertyArrayIndex == 0:
                property_type = Unsigned
            else:
                property_type = property_type._subtype
        try:
            return item.propertyValue.cast_out(property_type)
        except Exception as err:
            if _debug:
                TrendLogObject._debug("    - cast out failed: %r", err)
            return item.propertyValue


@bacpypes_debugging
class TrendLogObjectIR(TrendLogObject):
    """
    A local trend log object with BUFFER_READY intrinsic event reporting.
    """

    _debug: Callable[..., None]
    _event_algorithm: BufferReadyEventAlgorithm
    _defaulted = INTRINSIC_REPORTING_DEFAULTED + (
        "recordsSinceNotification",
        "lastNotifyRecord",
    )
    _required = (
        "notificationThreshold",
        "recordsSinceNotification",
        "lastNotifyRecord",
        "notificationClass",
        "eventEnable",
        "ackedTransitions",
        "notifyType",
        "eventTimeStamps",
        "eventDetectionEnable",
    )
    _optional = (
        "eventMessageTexts",
        "eventMessageTextsConfig",
        "eventAlgorithmInhibitRef",
        "eventAlgorithmInhibit",
    )

    def __init__(self, log_buffer: Optional[LogBuffer] = None, **kwargs) -> None:
        if _debug:
            TrendLogObjectIR._debug("__init__ ...")

        for attr, value in (
            ("recordsSinceNotification", 0),
            ("lastNotifyRecord", 0),
        ):
            if kwargs.get(attr, None) is None:
                kwargs[attr] = value
        intrinsic_reporting_defaults(kwargs, notify_type="event")

        super().__init__(log_buffer=log_buffer, **kwargs)

        # intrinsic event algorithm
        self._event_algorithm = BufferReadyEventAlgorithm(None, self)

    def _pre_delete(self) -> None:
        if _debug:
            TrendLogObjectIR._debug("_pre_delete")
        super()._pre_delete()

        # stop the intrinsic event reporting
        self._event_algorithm.stop()
