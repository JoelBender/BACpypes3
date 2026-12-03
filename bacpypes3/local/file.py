"""
File Object

A stream access File object with its file data held in memory.  BACnet/SC
uses these for the operational and issuer certificates of a secure-connect
Network Port (Clause 12.56).
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional, Union

from ..basetypes import DateTime, FileAccessMethod
from ..debugging import ModuleLogger, bacpypes_debugging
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


@bacpypes_debugging
class FileObject(_Object, _FileObject):
    """
    A local stream access File object.  The file data is the read-only
    `data` attribute, set_data() changes it and updates the File_Size and
    Modification_Date properties.
    """

    _debug: Callable[..., None]

    objectType = ObjectType.file

    _data: bytes

    def __init__(self, data: Optional[bytes] = None, **kwargs: Any) -> None:
        if _debug:
            FileObject._debug("__init__ %r", kwargs)

        default_kwargs: Dict[str, Any] = {
            "fileType": "",
            "archive": False,
            "readOnly": False,
            "fileAccessMethod": FileAccessMethod.streamAccess,
        }
        default_kwargs.update(kwargs)
        super().__init__(**default_kwargs)

        self._data = b""
        self.set_data(data or b"")

    @property
    def data(self) -> bytes:
        return self._data

    def set_data(self, value: bytes) -> None:
        self._data = bytes(value)
        self.fileSize = len(self._data)
        self.modificationDate = DateTime.now()

    def from_json_extra(self, extra: Dict[str, Any]) -> None:
        """Take the file data from a JSON object description, either a string
        or a list of lines, which suits PEM content."""
        if _debug:
            FileObject._debug("from_json_extra %r", list(extra))

        value: Union[None, str, list] = extra.get(JSON_FILE_DATA)
        if value is None:
            return
        if isinstance(value, list):
            value = "".join(line + "\n" for line in value)
        if not isinstance(value, str):
            raise TypeError(f"{JSON_FILE_DATA}: string or list of strings expected")
        self.set_data(value.encode("utf-8"))
