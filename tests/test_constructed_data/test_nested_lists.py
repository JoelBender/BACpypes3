"""
Test Nested Lists
-----------------

A list of lists has no encoding that keeps the boundaries between the lists,
only a BACnetARRAY of BACnetLIST has one (Clause 20.2.20), so SequenceOf() and
ListOf() refuse to make one.  Decoding a list stops at an element that consumes
no tags, which would otherwise be appended again and again.
"""

from __future__ import annotations

import signal
from contextlib import contextmanager

import pytest

from bacpypes3.constructeddata import ArrayOf, ListOf, Sequence, SequenceOf
from bacpypes3.primitivedata import Boolean, Integer, TagList, Unsigned


@contextmanager
def time_limit(seconds: int = 5):
    """Fail rather than hang when a decode never ends."""
    if not hasattr(signal, "SIGALRM"):
        yield
        return

    def expired(signum, frame):
        raise TimeoutError("decode didn't finish")

    previous = signal.signal(signal.SIGALRM, expired)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


class AllOptional(Sequence):
    """Decodes from no tags at all."""

    _order = ("a",)
    a = Unsigned(_context=0, _optional=True)


class WithTrailing(Sequence):
    """A list of AllOptional followed by another element."""

    _order = ("items", "flag")
    items = SequenceOf(AllOptional)
    flag = Boolean()


def boolean_tags() -> TagList:
    return TagList(Boolean(True).encode().tagList)


def test_sequence_of_list_of_refused():
    with pytest.raises(TypeError, match="sequences of lists disallowed"):
        SequenceOf(ListOf(Integer))


def test_list_of_list_of_refused():
    with pytest.raises(TypeError, match="nested lists disallowed"):
        ListOf(ListOf(Integer))


def test_array_of_list_of_allowed():
    """The one nested list with an encoding."""
    ArrayOf(ListOf(Integer))


@pytest.mark.parametrize("make_class", [SequenceOf, ListOf, ArrayOf])
def test_element_without_tags_stops(make_class):
    """An element that consumes no tags ends the list, the tags after it are
    left for what follows."""
    tag_list = boolean_tags()
    with time_limit():
        result = make_class(AllOptional).decode(tag_list)
    assert list(result) == []
    assert len(tag_list.tagList) == 1


def test_elements_then_one_without_tags():
    tag_list = TagList(
        AllOptional(a=1).encode().tagList
        + AllOptional(a=2).encode().tagList
        + Boolean(True).encode().tagList
    )
    with time_limit():
        result = SequenceOf(AllOptional).decode(tag_list)
    assert [element.a for element in result] == [1, 2]
    assert len(tag_list.tagList) == 1


def test_list_followed_by_another_element():
    """Like a list of AllOptional inside a Sequence."""
    with time_limit():
        result = WithTrailing.decode(boolean_tags())
    assert list(result.items) == []
    assert result.flag == 1
