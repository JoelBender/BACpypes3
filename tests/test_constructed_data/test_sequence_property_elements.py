"""
Test Sequence Property Elements
-------------------------------

An element defined as a property isn't set to None by Sequence.__init__.
Which elements are properties depends only on the class, so the metaclass
finds them once for each class instead of Sequence.__init__ checking each
unset element of each instance (#179).
"""

import inspect
import importlib
import pkgutil

import bacpypes3
from bacpypes3.basetypes import PropertyIdentifier
from bacpypes3.constructeddata import Sequence, SequenceMetaclass
from bacpypes3.local.analog import AnalogValueObject
from bacpypes3.primitivedata import Real, Unsigned


class Reading(Sequence):
    _order = ("count", "value")
    count = Unsigned()
    value = Real()


class ComputedReading(Reading):
    """The value is computed, so it is a property."""

    @property
    def value(self) -> Real:
        return Real(self.count * 1.5)


class MoreReading(ComputedReading):
    """Subclasses inherit the property."""


def test_property_elements_found_per_class():
    assert Reading._property_elements == frozenset()
    assert ComputedReading._property_elements == frozenset({"value"})
    assert MoreReading._property_elements == frozenset({"value"})


def test_property_element_not_cleared():
    reading = ComputedReading(count=2)
    assert reading.value == 3.0
    assert "value" not in vars(reading)

    # the plain element is set to None
    assert Reading(count=2).value is None


def test_signature_type_keeps_property_elements():
    """Types made for a context tag (Sequence(_context=n)) are classes made
    by the metaclass too."""
    context_type = type(ComputedReading(_context=1))
    assert context_type is not ComputedReading
    assert context_type._property_elements == frozenset({"value"})


async def test_local_object_property_elements():
    assert "propertyList" in AnalogValueObject._property_elements
    obj = AnalogValueObject(
        objectIdentifier=("analog-value", 1), objectName="av", presentValue=1.0
    )
    assert "propertyList" not in vars(obj)
    assert PropertyIdentifier("present-value") in obj.propertyList


def test_same_as_instance_check():
    """For every Sequence class in the package, the property elements found
    for the class are the ones an instance check finds."""
    for module in pkgutil.walk_packages(bacpypes3.__path__, "bacpypes3."):
        try:
            importlib.import_module(module.name)
        except ImportError:
            # an optional dependency isn't installed
            pass

    classes = list(SequenceMetaclass._structures)
    assert len(classes) > 400
    for cls in classes:
        instance = cls.__new__(cls)
        instance_check = {
            attr
            for attr in cls._elements
            if isinstance(inspect.getattr_static(instance, attr, None), property)
        }
        assert cls._property_elements == instance_check, cls
