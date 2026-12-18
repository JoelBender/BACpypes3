"""
Test Commandable Objects
------------------------

Commandable objects can be created without a presentValue, which is what
json_to_sequence() does before it fills in the properties.
"""

from copy import deepcopy

import pytest

from bacpypes3.basetypes import PriorityValue
from bacpypes3.json.util import json_to_sequence, sequence_to_json
from bacpypes3.local.analog import AnalogOutputObject, AnalogValueObjectCmd
from bacpypes3.local.binary import BinaryOutputObject, BinaryValueObjectCmd
from bacpypes3.local.multistate import MultiStateOutputObject


@pytest.mark.parametrize(
    "object_class",
    [
        AnalogOutputObject,
        AnalogValueObjectCmd,
        BinaryOutputObject,
        BinaryValueObjectCmd,
        MultiStateOutputObject,
    ],
)
async def test_no_present_value(object_class):
    obj = object_class()
    assert obj.presentValue is None
    assert obj.relinquishDefault is None


async def test_present_value_is_relinquish_default():
    obj = AnalogOutputObject(presentValue=5.0)
    assert obj.presentValue == 5.0
    assert obj.relinquishDefault == 5.0


async def test_first_present_value_is_relinquish_default():
    obj = AnalogOutputObject()
    obj.presentValue = 5.0
    obj.presentValue = 6.0
    assert obj.presentValue == 6.0
    assert obj.relinquishDefault == 5.0

    obj.priorityArray[15] = PriorityValue(null=())
    assert obj.presentValue == 5.0


@pytest.mark.parametrize(
    "object_class, object_type, present_value, relinquish_default",
    [
        (AnalogOutputObject, "analog-output", 50.0, 1.0),
        (BinaryOutputObject, "binary-output", "active", "inactive"),
    ],
)
async def test_from_json(object_class, object_type, present_value, relinquish_default):
    json = {
        "object-identifier": f"{object_type},1",
        "object-name": "test",
        "present-value": present_value,
        "relinquish-default": relinquish_default,
    }
    obj = json_to_sequence(dict(json), object_class)
    obj_json = sequence_to_json(obj)
    assert {attr: obj_json[attr] for attr in json} == json

    # nothing is commanding the object anymore
    obj.priorityArray[15] = PriorityValue(null=())
    assert sequence_to_json(obj)["present-value"] == relinquish_default


@pytest.mark.parametrize(
    "object_class, present_value",
    [(AnalogOutputObject, 5.0), (BinaryOutputObject, "active")],
)
async def test_json_round_trip(object_class, present_value):
    json = sequence_to_json(object_class(presentValue=present_value))
    obj = json_to_sequence(deepcopy(json), object_class)
    assert sequence_to_json(obj) == json
