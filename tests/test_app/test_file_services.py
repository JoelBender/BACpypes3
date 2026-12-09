#!/usr/bin/env python

"""
Test File Services
------------------

The AtomicReadFile and AtomicWriteFile services of an Application (Clauses
14.1 and 14.2): the server side against local File objects, the encoding of
the requests and acknowledgements, and the client helpers.
"""

import asyncio

import pytest

from bacpypes3.apdu import (
    APDU,
    APCISequence,
    AtomicReadFileACK,
    AtomicReadFileRequest,
    AtomicWriteFileACK,
    AtomicWriteFileRequest,
)
from bacpypes3.app import Application
from bacpypes3.basetypes import (
    AtomicReadFileACKAccessMethodChoice,
    AtomicReadFileACKAccessMethodRecordAccess,
    AtomicReadFileACKAccessMethodStreamAccess,
    AtomicReadFileRequestAccessMethodChoice,
    AtomicReadFileRequestAccessMethodChoiceRecordAccess,
    AtomicReadFileRequestAccessMethodChoiceStreamAccess,
    AtomicWriteFileRequestAccessMethodChoice,
    AtomicWriteFileRequestAccessMethodChoiceRecordAccess,
    AtomicWriteFileRequestAccessMethodChoiceStreamAccess,
)
from bacpypes3.errors import ExecutionError
from bacpypes3.local.file import FileObject
from bacpypes3.pdu import PDU, Address
from bacpypes3.primitivedata import ObjectIdentifier

ADDRESS = Address("1.2.3.4")


class FileApplication(Application):
    """Keeps the responses, and answers its own requests with the next
    prepared answer."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.responses = []
        self.requests = []
        self.answers = []

    async def response(self, apdu):
        self.responses.append(apdu)

    def request(self, apdu):
        self.requests.append(apdu)
        future = asyncio.Future()
        future.set_result(self.answers.pop(0))
        return future


@pytest.fixture
async def app():
    app = FileApplication()
    app.add_object(
        FileObject(b"hello world", objectIdentifier=("file", 1), objectName="stream")
    )
    app.add_object(
        FileObject(
            records=[b"rec0", b"rec1"],
            objectIdentifier=("file", 2),
            objectName="records",
        )
    )
    app.add_object(
        FileObject(
            b"fixed", objectIdentifier=("file", 3), objectName="ro", readOnly=True
        )
    )
    yield app
    app.close()


def read_stream_request(objid, position, count):
    return AtomicReadFileRequest(
        fileIdentifier=objid,
        accessMethod=AtomicReadFileRequestAccessMethodChoice(
            streamAccess=AtomicReadFileRequestAccessMethodChoiceStreamAccess(
                fileStartPosition=position, requestedOctetCount=count
            )
        ),
        source=ADDRESS,
    )


def write_stream_request(objid, position, data):
    return AtomicWriteFileRequest(
        fileIdentifier=objid,
        accessMethod=AtomicWriteFileRequestAccessMethodChoice(
            streamAccess=AtomicWriteFileRequestAccessMethodChoiceStreamAccess(
                fileStartPosition=position, fileData=data
            )
        ),
        source=ADDRESS,
    )


def round_trip(sequence):
    """Encode a request or acknowledgement and decode it back."""
    sequence.apduInvokeID = 1
    apdu = sequence.encode()
    for attr, value in (
        ("apduSeg", False),
        ("apduMor", False),
        ("apduSA", False),
        ("apduMaxSegs", 0),
        ("apduMaxResp", 5),
    ):
        if getattr(apdu, attr, None) is None:
            setattr(apdu, attr, value)
    result = APCISequence.decode(APDU.decode(PDU(apdu.encode().pduData)))
    assert type(result) is type(sequence)
    return result


async def test_read_stream(app):
    await app.do_AtomicReadFileRequest(read_stream_request(("file", 1), 6, 100))
    (ack,) = app.responses
    assert isinstance(ack, AtomicReadFileACK)
    assert ack.endOfFile
    assert ack.accessMethod.streamAccess.fileStartPosition == 6
    assert ack.accessMethod.streamAccess.fileData == b"world"

    ack = round_trip(ack)
    assert ack.accessMethod.streamAccess.fileData == b"world"


async def test_write_stream(app):
    await app.do_AtomicWriteFileRequest(write_stream_request(("file", 1), -1, b"!"))
    (ack,) = app.responses
    assert isinstance(ack, AtomicWriteFileACK)
    assert ack.fileStartPosition == 11
    assert app.get_object_id(ObjectIdentifier("file,1")).data == b"hello world!"


async def test_records(app):
    request = AtomicWriteFileRequest(
        fileIdentifier=("file", 2),
        accessMethod=AtomicWriteFileRequestAccessMethodChoice(
            recordAccess=AtomicWriteFileRequestAccessMethodChoiceRecordAccess(
                fileStartRecord=1, recordCount=2, fileRecordData=[b"REC1", b"rec2"]
            )
        ),
        source=ADDRESS,
    )
    await app.do_AtomicWriteFileRequest(round_trip(request))
    assert app.responses[-1].fileStartRecord == 1

    request = AtomicReadFileRequest(
        fileIdentifier=("file", 2),
        accessMethod=AtomicReadFileRequestAccessMethodChoice(
            recordAccess=AtomicReadFileRequestAccessMethodChoiceRecordAccess(
                fileStartRecord=0, requestedRecordCount=10
            )
        ),
        source=ADDRESS,
    )
    await app.do_AtomicReadFileRequest(request)
    record_access = app.responses[-1].accessMethod.recordAccess
    assert record_access.returnedRecordCount == 3
    assert list(record_access.fileRecordData) == [b"rec0", b"REC1", b"rec2"]


async def test_empty_record_list_decodes():
    """A read at the end of a record access file returns no records, which
    still decodes."""
    ack = AtomicReadFileACK(
        endOfFile=True,
        accessMethod=AtomicReadFileACKAccessMethodChoice(
            recordAccess=AtomicReadFileACKAccessMethodRecordAccess(
                fileStartRecord=2, returnedRecordCount=0, fileRecordData=[]
            )
        ),
    )
    ack = round_trip(ack)
    assert list(ack.accessMethod.recordAccess.fileRecordData) == []


@pytest.mark.parametrize(
    "request_fn, error_code",
    [
        (lambda: read_stream_request(("file", 9), 0, 1), "unknownObject"),
        (
            lambda: read_stream_request(("analog-value", 1), 0, 1),
            "inconsistentObjectType",
        ),
        (lambda: read_stream_request(("file", 2), 0, 1), "invalidFileAccessMethod"),
        (lambda: read_stream_request(("file", 1), 12, 1), "invalidFileStartPosition"),
        (lambda: write_stream_request(("file", 3), 0, b"x"), "fileAccessDenied"),
    ],
)
async def test_errors(app, request_fn, error_code):
    request = request_fn()
    handler = (
        app.do_AtomicReadFileRequest
        if isinstance(request, AtomicReadFileRequest)
        else app.do_AtomicWriteFileRequest
    )
    with pytest.raises(ExecutionError) as err:
        await handler(request)
    assert err.value.errorCode == error_code
    assert app.get_object_id(ObjectIdentifier("file,3")).data == b"fixed"


async def test_services_supported(app):
    services = app.get_services_supported()
    assert services["atomic-read-file"] and services["atomic-write-file"]


async def test_client_helpers(app):
    app.answers.append(
        AtomicReadFileACK(
            endOfFile=True,
            accessMethod=AtomicReadFileACKAccessMethodChoice(
                streamAccess=AtomicReadFileACKAccessMethodStreamAccess(
                    fileStartPosition=0, fileData=b"remote"
                )
            ),
        )
    )
    assert await app.read_stream(ADDRESS, "file,4", 0, 100) == (True, 0, b"remote")
    (request,) = app.requests
    assert request.pduDestination == ADDRESS
    assert request.accessMethod.streamAccess.requestedOctetCount == 100

    app.answers.append(AtomicWriteFileACK(fileStartPosition=0))
    assert await app.write_stream(ADDRESS, "file,1", 0, b"certificate") == 0
    assert app.requests[-1].accessMethod.streamAccess.fileData == b"certificate"
