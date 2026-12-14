"""
Log Buffer Storage
==================

The records of a local Trend Log object are kept in a store that is separate
from the object, so the "database" can be implemented in more than one way.
The object only uses the LogBuffer interface below, which is a read-only
sequence of LogRecord objects (oldest first) with a few mutators.

- ListLogBuffer keeps the records in a Python list, nothing is saved when the
  application stops.  This is the default.
- SQLiteLogBuffer keeps the records in a table of an SQLite database (the
  sqlite3 module in the standard library) along with the record counters, so
  the log and its sequence numbers survive a restart.

The ReadRange server uses a store directly when the object has one so it only
fetches the records that go into the response.
"""

from __future__ import annotations

import abc
from collections.abc import Sequence as _SequenceABC
from datetime import datetime as _datetime
from typing import (
    Any as _Any,
    Callable,
    Dict,
    Iterable,
    List,
    Optional,
    Tuple,
    Union,
    overload,
)

from ..debugging import bacpypes_debugging, ModuleLogger
from ..basetypes import LogRecord
from ..pdu import PDUData
from ..primitivedata import TagList

try:
    import sqlite3
except ImportError:  # pragma: no cover - some embedded builds leave it out
    sqlite3 = None  # type: ignore[assignment]

# some debugging
_debug = 0
_log = ModuleLogger(globals())

# the state that a persistent store keeps for the log object
STATE_KEYS = ("totalRecordCount", "lastNotifyRecord")

# reference date for turning timestamps into numbers
_EPOCH = _datetime(1900, 1, 1)


def _timestamp_value(record: LogRecord) -> Optional[_datetime]:
    """
    Return the Python datetime of a log record timestamp, or None when it is
    not specific enough to compare, the same rules as ReadRange by time.
    """
    # imported here, the service package imports a lot of things
    from ..service.object import _timestamp_value as _service_timestamp_value

    return _service_timestamp_value(getattr(record, "timestamp", None))


def _timestamp_number(value: Optional[_datetime]) -> Optional[float]:
    """Return a datetime as a sortable number of seconds, or None."""
    if value is None:
        return None
    return (value - _EPOCH).total_seconds()


@bacpypes_debugging
class LogBuffer(_SequenceABC):
    """
    Abstract base class of log record stores.  Positions start at zero for
    the oldest record, slices return a list of records.
    """

    _debug: Callable[..., None]

    def bind(self, obj: _Any) -> None:
        """
        Called by the log object when the store is attached to it, a store
        that needs to know the object (like a table name based on the object
        identifier) can override this.
        """
        if _debug:
            LogBuffer._debug("bind %r", obj)

    @abc.abstractmethod
    def __len__(self) -> int: ...

    @overload
    def __getitem__(self, index: int) -> LogRecord: ...

    @overload
    def __getitem__(self, index: slice) -> List[LogRecord]: ...

    @abc.abstractmethod
    def __getitem__(
        self, index: Union[int, slice]
    ) -> Union[LogRecord, List[LogRecord]]: ...

    @abc.abstractmethod
    def append(self, record: LogRecord) -> None:
        """Add a record to the end (newest) of the buffer."""

    @abc.abstractmethod
    def drop_oldest(self, count: int = 1) -> None:
        """Remove some number of the oldest records."""

    @abc.abstractmethod
    def clear(self) -> None:
        """Remove all of the records."""

    def extend(self, records: Iterable[LogRecord]) -> None:
        """Add a collection of records."""
        for record in records:
            self.append(record)

    def select_by_time(self, reference: _datetime, count: int) -> Tuple[int, int]:
        """
        Return the (start, stop) slice of the records for a ReadRange by time
        request.  When the count is positive the run starts with the first
        record that is newer than the reference time, when it is negative the
        run ends with the last one that is older.  Records without a usable
        timestamp are never an anchor.
        """
        if _debug:
            LogBuffer._debug("select_by_time %r %r", reference, count)

        from ..service.object import _select_by_time

        return _select_by_time(
            [_timestamp_value(record) for record in self[:]], reference, count
        )

    def load_state(self) -> Optional[Dict[str, int]]:
        """
        Return the saved log object state (see STATE_KEYS) or None if this
        store does not keep it or there is nothing saved.
        """
        return None

    def save_state(self, **state: int) -> None:
        """Save the log object state, nothing to do for a store in memory."""

    def close(self) -> None:
        """Release any resources, the store is no longer used."""


@bacpypes_debugging
class ListLogBuffer(LogBuffer):
    """
    A store that keeps the records in a Python list.
    """

    _debug: Callable[..., None]
    _records: List[LogRecord]

    def __init__(self, records: Optional[Iterable[LogRecord]] = None) -> None:
        if _debug:
            ListLogBuffer._debug("__init__")
        self._records = list(records) if records is not None else []

    def __len__(self) -> int:
        return len(self._records)

    def __getitem__(self, index):
        return self._records[index]

    def append(self, record: LogRecord) -> None:
        self._records.append(record)

    def drop_oldest(self, count: int = 1) -> None:
        if count > 0:
            del self._records[:count]

    def clear(self) -> None:
        self._records.clear()


@bacpypes_debugging
class SQLiteLogBuffer(LogBuffer):
    """
    A store that keeps the records in an SQLite database, one table for the
    records and another one for the counters of the log object.  More than
    one log object can share the same database file, each one has its own
    table which is named after the object identifier unless a table name is
    provided.

    Each change is committed when it is made, the calls are synchronous and
    must be made from the thread that created the store.
    """

    _debug: Callable[..., None]

    path: str
    table: Optional[str]
    _connection: Optional[_Any]

    def __init__(self, path: str, table: Optional[str] = None) -> None:
        if _debug:
            SQLiteLogBuffer._debug("__init__ %r %r", path, table)
        if sqlite3 is None:
            raise RuntimeError("the sqlite3 module is not available")
        if (table is not None) and (not table.isidentifier()):
            raise ValueError(f"invalid table name: {table!r}")

        self.path = path
        self.table = None
        self._connection = sqlite3.connect(path)
        if table is not None:
            self._create_tables(table)

    def bind(self, obj: _Any) -> None:
        """Name the table after the object if it doesn't already have one."""
        if _debug:
            SQLiteLogBuffer._debug("bind %r", obj)
        if self.table is None:
            object_type, instance = obj.objectIdentifier
            self._create_tables(f"{object_type.attr}_{instance}")

    def _create_tables(self, table: str) -> None:
        if _debug:
            SQLiteLogBuffer._debug("_create_tables %r", table)
        self.table = table
        with self._connection:
            self._connection.execute(
                f"CREATE TABLE IF NOT EXISTS {table} ("
                "pos INTEGER PRIMARY KEY AUTOINCREMENT, "
                "ts REAL, "
                "record BLOB NOT NULL)"
            )
            self._connection.execute(
                f"CREATE INDEX IF NOT EXISTS {table}_ts ON {table} (ts)"
            )
            self._connection.execute(
                f"CREATE TABLE IF NOT EXISTS {table}_state ("
                "key TEXT PRIMARY KEY, value INTEGER NOT NULL)"
            )

    def _cursor(self):
        if self._connection is None:
            raise RuntimeError("closed")
        if self.table is None:
            raise RuntimeError("not bound to a log object")
        return self._connection

    @staticmethod
    def encode_record(record: LogRecord) -> bytes:
        """Return the encoded form of a record."""
        return bytes(record.encode().encode().pduData)

    @staticmethod
    def decode_record(blob: bytes) -> LogRecord:
        """Return a record from its encoded form."""
        return LogRecord.decode(TagList.decode(PDUData(blob)))

    def __len__(self) -> int:
        (count,) = (
            self._cursor().execute(f"SELECT COUNT(*) FROM {self.table}").fetchone()
        )
        return count

    def __getitem__(self, index):
        length = len(self)
        if isinstance(index, slice):
            start, stop, step = index.indices(length)
            if stop <= start:
                return []
            rows = self._cursor().execute(
                f"SELECT record FROM {self.table} ORDER BY pos LIMIT ? OFFSET ?",
                (stop - start, start),
            )
            records = [self.decode_record(blob) for (blob,) in rows]
            return records[::step] if step != 1 else records

        if index < 0:
            index += length
        if (index < 0) or (index >= length):
            raise IndexError("log buffer index out of range")
        (blob,) = (
            self._cursor()
            .execute(
                f"SELECT record FROM {self.table} ORDER BY pos LIMIT 1 OFFSET ?",
                (index,),
            )
            .fetchone()
        )
        return self.decode_record(blob)

    def __iter__(self):
        rows = self._cursor().execute(f"SELECT record FROM {self.table} ORDER BY pos")
        for (blob,) in rows.fetchall():
            yield self.decode_record(blob)

    def append(self, record: LogRecord) -> None:
        if _debug:
            SQLiteLogBuffer._debug("append %r", record)
        with self._cursor() as connection:
            connection.execute(
                f"INSERT INTO {self.table} (ts, record) VALUES (?, ?)",
                (
                    _timestamp_number(_timestamp_value(record)),
                    self.encode_record(record),
                ),
            )

    def extend(self, records: Iterable[LogRecord]) -> None:
        with self._cursor() as connection:
            connection.executemany(
                f"INSERT INTO {self.table} (ts, record) VALUES (?, ?)",
                [
                    (
                        _timestamp_number(_timestamp_value(record)),
                        self.encode_record(record),
                    )
                    for record in records
                ],
            )

    def drop_oldest(self, count: int = 1) -> None:
        if _debug:
            SQLiteLogBuffer._debug("drop_oldest %r", count)
        if count <= 0:
            return
        with self._cursor() as connection:
            connection.execute(
                f"DELETE FROM {self.table} WHERE pos IN "
                f"(SELECT pos FROM {self.table} ORDER BY pos LIMIT ?)",
                (count,),
            )

    def clear(self) -> None:
        if _debug:
            SQLiteLogBuffer._debug("clear")
        with self._cursor() as connection:
            connection.execute(f"DELETE FROM {self.table}")

    def select_by_time(self, reference: _datetime, count: int) -> Tuple[int, int]:
        """
        Same as LogBuffer.select_by_time() using the timestamp column.  The
        anchor is the first record (in buffer order) newer than the reference
        or the last one older than it, records with a NULL timestamp never
        match, so the clock going backwards is handled the same way.
        """
        if _debug:
            SQLiteLogBuffer._debug("select_by_time %r %r", reference, count)
        connection = self._cursor()
        ts = _timestamp_number(reference)
        if count > 0:
            (pos,) = connection.execute(
                f"SELECT MIN(pos) FROM {self.table} WHERE ts > ?", (ts,)
            ).fetchone()
        else:
            (pos,) = connection.execute(
                f"SELECT MAX(pos) FROM {self.table} WHERE ts < ?", (ts,)
            ).fetchone()
        if pos is None:
            return (0, 0)

        # turn the row into a position in the buffer
        (index,) = connection.execute(
            f"SELECT COUNT(*) FROM {self.table} WHERE pos < ?", (pos,)
        ).fetchone()
        if count > 0:
            return (index, min(index + count, len(self)))
        else:
            return (max(index + count + 1, 0), index + 1)

    def load_state(self) -> Optional[Dict[str, int]]:
        rows = self._cursor().execute(f"SELECT key, value FROM {self.table}_state")
        state = {key: value for key, value in rows if key in STATE_KEYS}
        if _debug:
            SQLiteLogBuffer._debug("load_state %r", state)
        return state or None

    def save_state(self, **state: int) -> None:
        with self._cursor() as connection:
            connection.executemany(
                f"INSERT OR REPLACE INTO {self.table}_state (key, value) VALUES (?, ?)",
                [
                    (key, int(value))
                    for key, value in state.items()
                    if (key in STATE_KEYS) and (value is not None)
                ],
            )

    def close(self) -> None:
        if _debug:
            SQLiteLogBuffer._debug("close")
        if self._connection is not None:
            self._connection.close()
            self._connection = None
