#!/usr/bin/env python

"""
Test the local File object
--------------------------

Stream and record access to the file data held in memory (Clauses 12.13,
14.1 and 14.2): reading and writing at positions, appending, extending,
File_Size and Record_Count writes, the properties that follow the data, and
the data monitors.
"""

import pytest

from bacpypes3.basetypes import FileAccessMethod, PropertyIdentifier
from bacpypes3.errors import ExecutionError, PropertyError
from bacpypes3.local.file import (
    FileObject,
    LocalRecordAccessFileObject,
    LocalStreamAccessFileObject,
)


def stream(data=b"", **kwargs):
    return FileObject(data, objectIdentifier=("file", 1), objectName="f", **kwargs)


def records(*values, **kwargs):
    return FileObject(
        records=list(values), objectIdentifier=("file", 2), objectName="r", **kwargs
    )


def error_code(err):
    return err.value.errorCode


async def test_stream_read():
    f = stream(b"hello world")
    assert f.fileAccessMethod == FileAccessMethod.streamAccess
    assert f.fileSize == 11

    assert await f.read_stream(0, 5) == (False, 0, b"hello")
    assert await f.read_stream(6, 99) == (True, 6, b"world")

    # at the end of the file there is nothing left to read
    assert await f.read_stream(11, 5) == (True, 11, b"")

    # past the end, or before the start (Clause 14.1)
    for position in (12, -1):
        with pytest.raises(ExecutionError) as err:
            await f.read_stream(position, 1)
        assert error_code(err) == "invalidFileStartPosition"


async def test_stream_read_empty():
    """The certificate signing request of a port can be empty."""
    assert await stream().read_stream(0, 100) == (True, 0, b"")


async def test_stream_write():
    f = stream(b"hello world")

    # overwrite in place
    assert await f.write_stream(0, b"HELLO") == 0
    assert f.data == b"HELLO world"

    # append
    assert await f.write_stream(-1, b"!") == 11
    assert f.data == b"HELLO world!"

    # past the end extends the file (Clause 14.2)
    assert await f.write_stream(14, b"x") == 14
    assert f.data == b"HELLO world!\x00\x00x"
    assert f.fileSize == 15

    with pytest.raises(ExecutionError) as err:
        await f.write_stream(-2, b"x")
    assert error_code(err) == "invalidFileStartPosition"


async def test_record_read_write():
    f = records(b"rec0\n", b"rec1\n")
    assert f.fileAccessMethod == FileAccessMethod.recordAccess
    assert f.recordCount == 2
    assert f.fileSize == 10

    assert await f.read_record(0, 1) == (False, 0, [b"rec0\n"])
    assert await f.read_record(1, 9) == (True, 1, [b"rec1\n"])
    assert await f.read_record(2, 1) == (True, 2, [])
    with pytest.raises(ExecutionError):
        await f.read_record(3, 1)

    # replace, append, extend
    assert await f.write_record(1, 1, [b"REC1\n"]) == 1
    assert await f.write_record(-1, 1, [b"rec2\n"]) == 2
    assert await f.write_record(4, 2, [b"rec4\n", b"rec5\n"]) == 4
    assert f.records == [b"rec0\n", b"REC1\n", b"rec2\n", b"", b"rec4\n", b"rec5\n"]
    assert f.recordCount == 6
    assert f.data == b"rec0\nREC1\nrec2\nrec4\nrec5\n"

    with pytest.raises(ExecutionError) as err:
        await f.write_record(0, 2, [b"one"])
    assert error_code(err) == "inconsistentParameters"


async def test_wrong_access_method():
    with pytest.raises(ExecutionError) as err:
        await stream(b"x").read_record(0, 1)
    assert error_code(err) == "invalidFileAccessMethod"
    with pytest.raises(ExecutionError) as err:
        await records(b"x").write_stream(0, b"x")
    assert error_code(err) == "invalidFileAccessMethod"


async def test_file_size_write():
    f = stream(b"hello world")
    await f.write_property("fileSize", 5)
    assert f.data == b"hello"
    await f.write_property("fileSize", 7)
    assert f.data == b"hello\x00\x00"
    await f.write_property(PropertyIdentifier.fileSize, 0)
    assert f.data == b""

    f = records(b"a", b"b", b"c")
    await f.write_property("recordCount", 1)
    assert f.records == [b"a"]
    await f.write_property("recordCount", 2)
    assert f.records == [b"a", b""]


async def test_read_only():
    f = stream(b"hello", readOnly=True)
    with pytest.raises(PropertyError):
        await f.write_property("fileSize", 0)
    assert f.data == b"hello"


async def test_change_updates_properties_and_monitors():
    f = stream(b"one")
    f.archive = True
    changes = []
    f.add_data_monitor(lambda old, new: changes.append((old, new)))
    before = f.modificationDate

    await f.write_stream(0, b"two")
    assert changes == [(b"one", b"two")]
    assert f.archive is False or f.archive == 0
    assert f.modificationDate is not None
    assert before is not None

    # the same data again is not a change
    f.set_data(b"two")
    assert len(changes) == 1


async def test_json_file_data():
    f = stream()
    f.from_json_extra({"file-data": ["line 1", "line 2"]})
    assert f.data == b"line 1\nline 2\n"

    r = FileObject(
        objectIdentifier=("file", 3),
        objectName="r",
        fileAccessMethod="record-access",
    )
    r.from_json_extra({"file-data": ["one", "two"]})
    assert r.records == [b"one", b"two"]


async def test_subclasses():
    assert (
        LocalStreamAccessFileObject(objectIdentifier=("file", 1), objectName="s").data
        == b""
    )
    assert (
        LocalRecordAccessFileObject(
            objectIdentifier=("file", 2), objectName="r"
        ).records
        == []
    )
    with pytest.raises(ValueError):
        LocalStreamAccessFileObject(
            objectIdentifier=("file", 1),
            objectName="s",
            fileAccessMethod="record-access",
        )
    with pytest.raises(ValueError):
        stream().set_records([b"x"])
