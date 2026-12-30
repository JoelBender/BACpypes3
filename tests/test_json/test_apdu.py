"""Tests for JSON encoding and decoding of APDUs."""

import json

import pytest

from bacpypes3.apdu import (
    ReadPropertyACK,
    ReadPropertyRequest,
    SimpleAckPDU,
    WhoIsRequest,
    WritePropertyRequest,
)
from bacpypes3.constructeddata import Any
from bacpypes3.json import apdu_to_json, json_to_apdu
from bacpypes3.primitivedata import Real


@pytest.mark.parametrize(
    "apdu",
    [
        ReadPropertyRequest(
            objectIdentifier="analog-value,1",
            propertyIdentifier="present-value",
        ),
        WritePropertyRequest(
            objectIdentifier="analog-value,1",
            propertyIdentifier="present-value",
            propertyValue=Any(Real(21.5)),
            priority=8,
        ),
        WhoIsRequest(deviceInstanceRangeLowLimit=0, deviceInstanceRangeHighLimit=10),
        ReadPropertyACK(
            objectIdentifier="analog-value,1",
            propertyIdentifier="present-value",
            propertyValue=Any(Real(21.5)),
        ),
        SimpleAckPDU(15, 7),
    ],
    ids=["read-property", "write-property", "who-is", "read-property-ack", "ack"],
)
def test_apdu_json_roundtrip(apdu):
    json_value = json.dumps(apdu_to_json(apdu))
    decoded = json_to_apdu(json.loads(json_value))

    assert type(decoded) is type(apdu)
    assert decoded.apduService == apdu.apduService
    assert decoded.encode().pduData == apdu.encode().pduData
    assert json.dumps(apdu_to_json(decoded)) == json_value
