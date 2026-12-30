"""
Test Object Attribute Lookup
----------------------------

Reading or writing an element of a local object looks for a property only for
the elements the class defines as properties (_property_elements, PR #246),
the others don't pay for inspect.getattr_static().  Elements defined as
properties, with plain or coroutine functions, still go through them.
"""

from __future__ import annotations

import inspect

import pytest

from bacpypes3.local.analog import AnalogValueObject
from bacpypes3.primitivedata import Real


@pytest.fixture
def lookups(monkeypatch):
    """The attribute names inspect.getattr_static() is asked about."""
    names = []
    original = inspect.getattr_static

    def counting(obj, attr, *args):
        names.append(attr)
        return original(obj, attr, *args)

    monkeypatch.setattr(inspect, "getattr_static", counting)
    return names


def analog_value(cls=AnalogValueObject, **kwargs):
    return cls(
        objectIdentifier="analog-value,1",
        objectName="av",
        presentValue=1.0,
        **kwargs,
    )


def test_plain_element_skips_lookup(lookups):
    obj = analog_value()
    lookups.clear()

    assert obj.presentValue == 1.0
    obj.presentValue = 2.0
    assert obj.presentValue == 2.0
    assert "presentValue" not in lookups


def test_property_element_is_looked_up(lookups):
    obj = analog_value()
    lookups.clear()

    assert obj.objectName == "av"
    assert lookups == ["objectName"]

    obj.objectName = "av-2"
    assert obj.objectName == "av-2"


class ComputedValue(AnalogValueObject):
    """Present_Value is a property."""

    @property
    def presentValue(self) -> Real:
        return Real(self._value * 2)

    @presentValue.setter
    def presentValue(self, value) -> None:
        self._value = float(value)


class AsyncValue(AnalogValueObject):
    """Present_Value is a property with coroutine functions."""

    @property
    async def presentValue(self) -> Real:
        return Real(self._value * 3)

    @presentValue.setter
    async def presentValue(self, value) -> None:
        self._value = float(value)


@pytest.mark.parametrize("cls, factor", [(ComputedValue, 2), (AsyncValue, 3)])
def test_property_present_value(cls, factor):
    assert "presentValue" in cls._property_elements

    # set after the object is made, Sequence.__init__ doesn't await a
    # coroutine setter
    obj = cls(objectIdentifier="analog-value,1", objectName="av")
    obj._value = 1.0
    assert obj.presentValue == 1.0 * factor

    obj.presentValue = Real(5.0)
    assert obj.presentValue == 5.0 * factor
    assert "presentValue" not in vars(obj)


def test_instance_attribute_does_not_hide_property():
    """A property is a data descriptor, so the class decides, like the
    _property_elements check."""
    obj = analog_value(ComputedValue)
    obj.__dict__["presentValue"] = Real(99.0)
    assert obj.presentValue == 2.0
