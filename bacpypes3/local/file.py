"""
File Object

A File object with its file data held in memory, accessed as a stream of
octets or as records, depending on its File_Access_Method (Clause 12.13).
The FileServices of bacpypes3.service.file read and write it with
AtomicReadFile and AtomicWriteFile (Clauses 14.1 and 14.2).  BACnet/SC uses
stream access File objects for the operational and issuer certificates and
the certificate signing request of a secure-connect Network Port (Clause
12.56).
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from ..basetypes import DateTime, FileAccessMethod, PropertyIdentifier
from ..debugging import ModuleLogger, bacpypes_debugging
from ..errors import ExecutionError, PropertyError
from ..object import FileObject as _FileObject
from ..primitivedata import ObjectType

from .object import Object as _Object

# some debugging
_debug = 0
_log = ModuleLogger(globals())

# this is for sample applications
_vendor_id = 999

# the key of the file data in a JSON object description, it is not a
# property: file data is read and written with AtomicReadFile and
# AtomicWriteFile
JSON_FILE_DATA = "file-data"

# called with the file data before and after a change
DataMonitor = Callable[[bytes, bytes], None]


@bacpypes_debugging
class FileObject(_Object, _FileObject):
    """
    A local File object.  A stream access file has its file data in the
    read-only `data` attribute, set_data() changes it.  A record access file
    has its records in the read-only `records` attribute, set_records()
    changes them, and `data` is the records one after the other.  Every
    change updates File_Size, Record_Count, Modification_Date and Archive,
    and is passed to the data monitors.
    """

    _debug: Callable[..., None]

    objectType = ObjectType.file

    _data: bytes
    _records: List[bytes]
    _data_monitors: List[DataMonitor]

    def __init__(
        self,
        data: Optional[bytes] = None,
        *,
        records: Optional[Sequence[bytes]] = None,
        **kwargs: Any,
    ) -> None:
        if _debug:
            FileObject._debug("__init__ %r", kwargs)

        default_kwargs: Dict[str, Any] = {
            "fileType": "",
            "archive": False,
            "readOnly": False,
            "fileAccessMethod": (
                FileAccessMethod.recordAccess
                if records is not None
                else FileAccessMethod.streamAccess
            ),
        }
        default_kwargs.update(kwargs)
        super().__init__(**default_kwargs)

        self._data = b""
        self._records = []
        self._data_monitors = []
        if self.record_access:
            if data is not None:
                raise ValueError("a record access file has records, not data")
            self.set_records(records or [])
        else:
            if records is not None:
                raise ValueError("a stream access file has data, not records")
            self.set_data(data or b"")

    @property
    def record_access(self) -> bool:
        return self.fileAccessMethod == FileAccessMethod.recordAccess

    #
    #   file data
    #

    @property
    def data(self) -> bytes:
        """The file data, of a record access file the records one after the
        other."""
        if self.record_access:
            return b"".join(self._records)
        return self._data

    @property
    def records(self) -> List[bytes]:
        if not self.record_access:
            raise AttributeError("a stream access file has no records")
        return list(self._records)

    def set_data(self, value: bytes) -> None:
        """Replace the file data of a stream access file."""
        if self.record_access:
            raise ValueError("a record access file has records, use set_records()")
        old = self._data
        self._data = bytes(value)
        self._changed(old)

    def set_records(self, value: Sequence[bytes]) -> None:
        """Replace the records of a record access file."""
        if not self.record_access:
            raise ValueError("a stream access file has data, use set_data()")
        old = self.data
        self._records = [bytes(record) for record in value]
        self.recordCount = len(self._records)
        self._changed(old)

    def _changed(self, old: bytes) -> None:
        """The file data was changed, by AtomicWriteFile, File_Size or
        Record_Count, or locally (Clause 12.13)."""
        new = self.data
        self.fileSize = len(new)
        self.modificationDate = DateTime.now()
        self.archive = False
        if new != old:
            for fn in list(self._data_monitors):
                fn(old, new)

    def add_data_monitor(self, fn: DataMonitor) -> None:
        """Call fn with the old and new file data when it changes."""
        self._data_monitors.append(fn)

    def remove_data_monitor(self, fn: DataMonitor) -> None:
        self._data_monitors.remove(fn)

    #
    #   AtomicReadFile and AtomicWriteFile (Clauses 14.1 and 14.2)
    #

    def _check_access(self, record_access: bool) -> None:
        if record_access != self.record_access:
            raise ExecutionError("services", "invalidFileAccessMethod")

    async def read_stream(
        self, file_start_position: int, requested_octet_count: int
    ) -> Tuple[bool, int, bytes]:
        """Read octets, return the end of file flag, the start position and
        the octets.  A read at the end of the file returns no octets."""
        if _debug:
            FileObject._debug(
                "read_stream %r %r", file_start_position, requested_octet_count
            )
        self._check_access(False)
        if (file_start_position < 0) or (file_start_position > len(self._data)):
            raise ExecutionError("services", "invalidFileStartPosition")

        file_data = self._data[
            file_start_position : file_start_position + requested_octet_count
        ]
        end_of_file = (file_start_position + len(file_data)) >= len(self._data)
        return end_of_file, file_start_position, file_data

    async def write_stream(self, file_start_position: int, file_data: bytes) -> int:
        """Write octets starting at a position, -1 appends, a position past
        the end extends the file with zero octets.  Return the position the
        octets were written at."""
        if _debug:
            FileObject._debug("write_stream %r %r", file_start_position, file_data)
        self._check_access(False)
        if file_start_position == -1:
            file_start_position = len(self._data)
        elif file_start_position < 0:
            raise ExecutionError("services", "invalidFileStartPosition")

        data = self._data
        if file_start_position > len(data):
            data += b"\x00" * (file_start_position - len(data))
        end = file_start_position + len(file_data)
        self.set_data(data[:file_start_position] + bytes(file_data) + data[end:])
        return file_start_position

    async def read_record(
        self, file_start_record: int, requested_record_count: int
    ) -> Tuple[bool, int, List[bytes]]:
        """Read records, return the end of file flag, the start record and
        the records.  A read at the end of the file returns no records."""
        if _debug:
            FileObject._debug(
                "read_record %r %r", file_start_record, requested_record_count
            )
        self._check_access(True)
        if (file_start_record < 0) or (file_start_record > len(self._records)):
            raise ExecutionError("services", "invalidFileStartPosition")

        records = self._records[
            file_start_record : file_start_record + requested_record_count
        ]
        end_of_file = (file_start_record + len(records)) >= len(self._records)
        return end_of_file, file_start_record, records

    async def write_record(
        self, file_start_record: int, record_count: int, file_record_data: List[bytes]
    ) -> int:
        """Write records starting at a record, replacing the ones that are
        there, -1 appends, a record past the end extends the file with empty
        records.  Return the record the records were written at."""
        if _debug:
            FileObject._debug(
                "write_record %r %r %r",
                file_start_record,
                record_count,
                file_record_data,
            )
        self._check_access(True)
        if record_count != len(file_record_data):
            raise ExecutionError("services", "inconsistentParameters")
        if file_start_record == -1:
            file_start_record = len(self._records)
        elif file_start_record < 0:
            raise ExecutionError("services", "invalidFileStartPosition")

        records = list(self._records)
        if file_start_record > len(records):
            records.extend([b""] * (file_start_record - len(records)))
        end = file_start_record + len(file_record_data)
        records[file_start_record:end] = [bytes(r) for r in file_record_data]
        self.set_records(records)
        return file_start_record

    #
    #   File_Size and Record_Count (Clause 12.13)
    #

    async def write_property(  # type: ignore[override]
        self,
        attr: Union[int, str],
        value: Any,
        index: Optional[int] = None,
        priority: Optional[int] = None,
    ) -> None:
        """Writing File_Size of a stream access file, or Record_Count of a
        record access file, truncates or extends it, unless it is
        read-only."""
        if isinstance(attr, int):
            attr = PropertyIdentifier(attr).attr

        if attr == "fileSize" and not self.record_access:
            self._check_writable(index)
            size = int(value)
            data = self._data[:size]
            self.set_data(data + b"\x00" * (size - len(data)))
            return
        if attr == "recordCount" and self.record_access:
            self._check_writable(index)
            count = int(value)
            records = self._records[:count]
            self.set_records(records + [b""] * (count - len(records)))
            return

        await super().write_property(attr, value, index, priority)

    def _check_writable(self, index: Optional[int]) -> None:
        if index is not None:
            raise PropertyError("propertyIsNotAnArray")
        if self.readOnly:
            raise PropertyError("writeAccessDenied")

    #
    #   JSON
    #

    def from_json_extra(self, extra: Dict[str, Any]) -> None:
        """Take the file data from a JSON object description.  For a stream
        access file it is a string or a list of lines, which suits PEM
        content.  For a record access file it is a list of records."""
        if _debug:
            FileObject._debug("from_json_extra %r", list(extra))

        value: Union[None, str, list] = extra.get(JSON_FILE_DATA)
        if value is None:
            return
        if self.record_access:
            if not isinstance(value, list) or not all(
                isinstance(record, str) for record in value
            ):
                raise TypeError(f"{JSON_FILE_DATA}: list of strings expected")
            self.set_records([record.encode("utf-8") for record in value])
            return

        if isinstance(value, list):
            value = "".join(line + "\n" for line in value)
        if not isinstance(value, str):
            raise TypeError(f"{JSON_FILE_DATA}: string or list of strings expected")
        self.set_data(value.encode("utf-8"))


@bacpypes_debugging
class LocalStreamAccessFileObject(FileObject):
    """A local stream access File object."""

    _debug: Callable[..., None]

    def __init__(self, data: Optional[bytes] = None, **kwargs: Any) -> None:
        method = kwargs.setdefault("fileAccessMethod", FileAccessMethod.streamAccess)
        if FileAccessMethod(method) != FileAccessMethod.streamAccess:
            raise ValueError("inconsistent file access method")
        super().__init__(data, **kwargs)


@bacpypes_debugging
class LocalRecordAccessFileObject(FileObject):
    """A local record access File object."""

    _debug: Callable[..., None]

    def __init__(
        self, records: Optional[Sequence[bytes]] = None, **kwargs: Any
    ) -> None:
        method = kwargs.setdefault("fileAccessMethod", FileAccessMethod.recordAccess)
        if FileAccessMethod(method) != FileAccessMethod.recordAccess:
            raise ValueError("inconsistent file access method")
        super().__init__(records=records or [], **kwargs)
