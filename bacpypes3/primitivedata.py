"""
Primitive Data Types
"""

from __future__ import annotations

import sys
import inspect
import struct
import datetime
import time
import re

from enum import IntEnum

from typing import (
    Any as _Any,
    Callable,
    cast,
    Dict,
    FrozenSet,
    Iterable,
    Iterator,
    List as _List,
    Optional,
    TextIO,
    Tuple,
    Type,
    Union,
)

from .debugging import ModuleLogger, bacpypes_debugging, btox
from .errors import DecodingError, InvalidTag, PropertyError
from .pdu import PDUData

# some debugging
_debug = 0
_log = ModuleLogger(globals())


# enumeration names are analog-value rather that analogValue
_unupper_re = re.compile(r"([A-Z])([A-Z]+)([A-Z][a-z])")
_trailing_uppers_re = re.compile(r"([A-Z])([A-Z]+)$")
_wordsplit_re = re.compile(r"([a-z0-9])([A-Z]+)(?=.)")


def attr_to_asn1(k):
    """
    Translate enumeration names like 'analogValue' into 'analog-value'.
    """
    # translate DHCPSnork to DhcpSnork
    k = _unupper_re.sub(
        lambda m: m.groups()[0] + m.groups()[1].lower() + m.groups()[2], k
    )

    # translate subscribeCOV to subscribeCov
    k = _trailing_uppers_re.sub(lambda m: m.groups()[0] + m.groups()[1].lower(), k)

    # translate lowerCamel to lower-camel
    k = _wordsplit_re.sub(lambda m: m.groups()[0] + "-" + m.groups()[1].lower(), k)

    # more exceptions
    k = k.replace("-ipnat-", "-ip-nat-")
    k = k.replace("-ipudp-", "-ip-udp-")

    return k


class TagClass(IntEnum):
    application = 0
    context = 1
    opening = 2
    closing = 3


class TagNumber(IntEnum):
    null = 0
    boolean = 1
    unsigned = 2
    integer = 3
    real = 4
    double = 5
    octetString = 6
    characterString = 7
    bitString = 8
    enumerated = 9
    date = 10
    time = 11
    objectIdentifier = 12
    reserved13 = 13
    reserved14 = 14
    reserved15 = 15


class Tag:
    """
    Amazing documentation here.
    """

    tag_class: TagClass
    tag_number: Union[TagNumber, int]
    tag_lvt: int
    tag_data: bytes

    _app_tag_name = [
        "null",
        "boolean",
        "unsigned",
        "integer",
        "real",
        "double",
        "octetString",
        "characterString",
        "bitString",
        "enumerated",
        "date",
        "time",
        "objectIdentifier",
        "reserved13",
        "reserved14",
        "reserved15",
    ]
    # the class to build for an application tag
    _app_tag_class: _List[type]

    # classes an application tagged element must be a subclass of
    _app_tag_match: _List[type]

    def __init__(self, *args: _Any) -> None:
        if args:
            if (len(args) == 1) and isinstance(args[0], PDUData):
                self.decode(args[0])
            elif len(args) >= 2:
                self.set(*args)
            else:
                raise ValueError("invalid Tag ctor arguments")

    def set(
        self,
        tclass: TagClass,
        tnum: Union[int, TagNumber],
        tlvt: int = 0,
        tdata: bytes = b"",
    ) -> None:
        """Set the attributes of the tag."""
        if isinstance(tdata, bytearray):
            tdata = bytes(tdata)
        elif not isinstance(tdata, bytes):
            raise TypeError("tag data must be bytes or bytearray")

        self.tag_class = tclass
        self.tag_number = tnum
        self.tag_lvt = tlvt
        self.tag_data = tdata

    def set_app_data(self, tnum: TagNumber, tdata: bytes) -> None:
        """Set the attributes of the tag as an application tag."""
        if isinstance(tdata, bytearray):
            tdata = bytes(tdata)
        elif not isinstance(tdata, bytes):
            raise TypeError("tag data must be bytes or bytearray")

        self.tag_class = TagClass.application
        self.tag_number = tnum
        self.tag_lvt = len(tdata)
        self.tag_data = tdata

    def encode(self) -> PDUData:
        """Encode a tag on the end of the PDU."""
        pdu_data = PDUData()

        # check for special encoding
        if self.tag_class == TagClass.context:
            data = 0x08
        elif self.tag_class == TagClass.opening:
            data = 0x0E
        elif self.tag_class == TagClass.closing:
            data = 0x0F
        else:
            data = 0x00

        # encode the tag number part
        if self.tag_number < 15:
            data += self.tag_number << 4
        else:
            data += 0xF0

        # encode the length/value/type part
        if self.tag_lvt < 5:
            data += self.tag_lvt
        else:
            data += 0x05

        # save this and the extended tag value
        pdu_data.put(data)
        if self.tag_number >= 15:
            pdu_data.put(self.tag_number)

        # really short lengths are already done
        if self.tag_lvt >= 5:
            if self.tag_lvt <= 253:
                pdu_data.put(self.tag_lvt)
            elif self.tag_lvt <= 65535:
                pdu_data.put(254)
                pdu_data.put_short(self.tag_lvt)
            else:
                pdu_data.put(255)
                pdu_data.put_long(self.tag_lvt)

        # now put the data
        pdu_data.put_data(self.tag_data)

        return pdu_data

    @classmethod
    def decode(cls, pdu_data: PDUData) -> Tag:
        """Decode a tag from the PDU."""
        try:
            tag = Tag()

            initial_octet = pdu_data.get()

            # extract the type
            tag.tag_class = TagClass((initial_octet >> 3) & 0x01)

            # extract the tag number
            tag.tag_number = initial_octet >> 4
            if tag.tag_number == 0x0F:
                tag.tag_number = pdu_data.get()

            # extract the length
            tag.tag_lvt = initial_octet & 0x07
            if tag.tag_lvt == 5:
                tag.tag_lvt = pdu_data.get()
                if tag.tag_lvt == 254:
                    tag.tag_lvt = pdu_data.get_short()
                elif tag.tag_lvt == 255:
                    tag.tag_lvt = pdu_data.get_long()
            elif tag.tag_lvt == 6:
                tag.tag_class = TagClass.opening
                tag.tag_lvt = 0
            elif tag.tag_lvt == 7:
                tag.tag_class = TagClass.closing
                tag.tag_lvt = 0

            # application tagged boolean has no more data
            if (tag.tag_class == TagClass.application) and (
                tag.tag_number == TagNumber.boolean
            ):
                # tag_lvt contains value
                tag.tag_data = b""
            else:
                # tag_lvt contains length
                tag.tag_data = pdu_data.get_data(tag.tag_lvt)
        except DecodingError as err:
            raise InvalidTag(f"invalid tag encoding: {err}") from err

        return tag

    def app_to_context(self, context: int) -> Tag:
        """Return a context tag from an application tag."""
        if self.tag_class != TagClass.application:
            raise ValueError("application tag required")

        # application tagged boolean now has data
        if self.tag_number == TagNumber.boolean:
            return ContextTag(context, bytearray([self.tag_lvt]))
        else:
            return ContextTag(context, self.tag_data)

    def context_to_app(self, tag_number: TagNumber) -> Tag:
        """Return an application tag from a context tag."""
        if self.tag_class != TagClass.context:
            raise ValueError("context tag required")

        # context booleans have value in data
        if tag_number == TagNumber.boolean:
            return Tag(
                TagClass.application,
                TagNumber.boolean,
                struct.unpack("B", self.tag_data)[0],
                b"",
            )
        else:
            return ApplicationTag(tag_number, self.tag_data)

    def app_to_object(self) -> Union[Atomic, None]:
        """Return the application object encoded by the tag."""
        if self.tag_class != TagClass.application:
            raise ValueError("application tag required")

        # get the class to build
        cls = cast(Type["Atomic"], self._app_tag_class[self.tag_number])
        if not cls:
            return None

        # tell the class to decode this tag and return an object
        return cast(Atomic, cls.decode(TagList([self])))

    def __repr__(self) -> str:
        sname = self.__module__ + "." + self.__class__.__name__
        try:
            if self.tag_class == TagClass.opening:
                desc = "(open(%d))" % (self.tag_number,)
            elif self.tag_class == TagClass.closing:
                desc = "(close(%d))" % (self.tag_number,)
            elif self.tag_class == TagClass.context:
                desc = "(context(%d))" % (self.tag_number,)
            elif self.tag_class == TagClass.application:
                desc = "(%s)" % (self._app_tag_name[self.tag_number],)
            else:
                raise ValueError("invalid tag class")
        except Exception:
            desc = "(?)"

        return "<" + sname + desc + " instance at 0x%08x" % (id(self),) + ">"

    def __eq__(self, tag: _Any) -> bool:
        """Tags are equal if all the attributes are equal."""
        assert isinstance(tag, Tag)

        return (
            (self.tag_class == tag.tag_class)
            and (self.tag_number == tag.tag_number)
            and (self.tag_lvt == tag.tag_lvt)
            and (self.tag_data == tag.tag_data)
        )

    def __ne__(self, arg: _Any) -> bool:
        """Inverse of __eq__."""
        return not self.__eq__(arg)

    def debug_contents(
        self,
        indent: int = 1,
        file: TextIO = sys.stderr,
        _ids: Optional[_List[_Any]] = None,
    ) -> None:
        # object reference first
        file.write("%s%r\n" % ("    " * indent, self))
        indent += 1

        # tag class
        msg = "%stag_class = %s " % ("    " * indent, self.tag_class)
        if self.tag_class == TagClass.application:
            msg += "application"
        elif self.tag_class == TagClass.context:
            msg += "context"
        elif self.tag_class == TagClass.opening:
            msg += "opening"
        elif self.tag_class == TagClass.closing:
            msg += "closing"
        else:
            msg += "?"
        file.write(msg + "\n")

        # tag number
        msg = "%stag_number = %d " % ("    " * indent, self.tag_number)
        if self.tag_class == TagClass.application:
            try:
                msg += self._app_tag_name[self.tag_number]
            except Exception:
                msg += "?"
        file.write(msg + "\n")

        # length, value, type
        file.write("%stag_lvt = %s\n" % ("    " * indent, self.tag_lvt))

        # data
        file.write("%stag_data = '%s'\n" % ("    " * indent, btox(self.tag_data, ".")))

    def dict_contents(
        self,
        use_dict: Optional[Dict[str, _Any]] = None,
        *,
        as_class: Union[Callable[[], Dict[str, _Any]]] = dict,
        include_data: Optional[bool] = True,
    ):
        # make/extend the dictionary of content
        if use_dict is None:
            use_dict = as_class()

        if self.tag_class == TagClass.opening:
            use_dict.__setitem__("open", self.tag_number)
        elif self.tag_class == TagClass.closing:
            use_dict.__setitem__("close", self.tag_number)
        elif self.tag_class == TagClass.context:
            use_dict.__setitem__("context", self.tag_number)
        elif self.tag_class == TagClass.application:
            use_dict.__setitem__(
                self._app_tag_name[self.tag_number], self.app_to_object()
            )

        if include_data:
            use_dict.__setitem__("number", self.tag_number)
            use_dict.__setitem__("lvt", self.tag_lvt)
            use_dict.__setitem__("data", btox(self.tag_data, "."))

        # return what we built/updated
        return use_dict


class ApplicationTag(Tag):
    """
    Amazing documentation here.
    """

    def __init__(self, *args: _Any) -> None:
        if len(args) == 1 and isinstance(args[0], PDUData):
            Tag.__init__(self, args[0])
            if self.tag_class != TagClass.application:
                raise InvalidTag("application tag not decoded")
        elif len(args) == 2:
            tnum, tdata = args
            Tag.__init__(self, TagClass.application, tnum, len(tdata), tdata)
        else:
            raise ValueError("ApplicationTag ctor requires a type and data or PDUData")


class ContextTag(Tag):
    """
    Amazing documentation here.
    """

    def __init__(self, context: int, data: Union[bytes, bytearray]) -> None:
        Tag.__init__(self, TagClass.context, context, len(data), data)


class OpeningTag(Tag):
    """
    Amazing documentation here.
    """

    def __init__(self, context: int) -> None:
        Tag.__init__(self, TagClass.opening, context)


class ClosingTag(Tag):
    """
    Amazing documentation here.
    """

    def __init__(self, context: int) -> None:
        Tag.__init__(self, TagClass.closing, context)


class TagList(Iterable):
    """
    Amazing documentation here.
    """

    tagList: _List[Tag]

    def __init__(self, arg: Union[_List[Tag], TagList, PDUData, None] = None) -> None:
        self.tagList = []

        if isinstance(arg, list):
            self.tagList = arg
        elif isinstance(arg, TagList):
            self.tagList = arg.tagList[:]
        elif isinstance(arg, PDUData):
            self.decode(arg)

    def append(self, tag: Tag) -> None:
        self.tagList.append(tag)

    def extend(self, taglist: Iterable[Tag]) -> None:
        self.tagList.extend(taglist)

    def __getitem__(self, item: int) -> Tag:
        return self.tagList[item]

    def __len__(self) -> int:
        return len(self.tagList)

    def __iter__(self) -> Iterator[Tag]:
        return iter(self.tagList)

    def __eq__(self, other: object) -> bool:
        """Tag lists are equal if all the tags are equal."""
        if not isinstance(other, TagList):
            return NotImplemented
        if len(self) != len(other):
            return False
        return all(x == y for x, y in zip(self.tagList, other.tagList))

    def __ne__(self, arg: _Any) -> bool:
        """Inverse of __eq__."""
        return not self.__eq__(arg)

    def peek(self) -> Union[Tag, None]:
        """Return the tag at the front of the list."""
        if self.tagList:
            return self.tagList[0]
        else:
            return None

    def push(self, tag: Tag) -> None:
        """Return a tag back to the front of the list."""
        self.tagList = [tag] + self.tagList

    def pop(self) -> Union[Tag, None]:
        """Remove the tag from the front of the list and return it."""
        if self.tagList:
            tag = self.tagList[0]
            del self.tagList[0]
            return tag
        else:
            return None

    def pop_context(self) -> TagList:
        """Return a list of one application or context encoded tag, or a list
        of tags with matching opening/closing pairs.
        """
        # peek at the first tag
        tag = self.peek()
        if not tag:
            return TagList([])

        # application or context encoded tag
        if (tag.tag_class == TagClass.application) or (
            tag.tag_class == TagClass.context
        ):
            self.pop()
            return TagList([tag])

        # don't step on someone elses closing tag
        if tag.tag_class == TagClass.closing:
            return TagList([])

        # forward pass
        i = 0
        lvl = 0
        while i < len(self.tagList):
            tag = self.tagList[i]
            if tag.tag_class == TagClass.opening:
                lvl += 1
            elif tag.tag_class == TagClass.closing:
                lvl -= 1
                if lvl == 0:
                    break
            i += 1

        # make sure we have a matched pair
        if lvl != 0:
            raise InvalidTag("mismatched open/close tags")

        # result is the list of tags
        tag_list = TagList(self.tagList[: i + 1])
        del self.tagList[: i + 1]

        return tag_list

    def encode(self) -> PDUData:
        """Encode the tag list."""
        pdu_data = PDUData()
        for tag in self.tagList:
            pdu_data.put_data(tag.encode().pduData)
        return pdu_data

    @classmethod
    def decode(cls, pdu_data: PDUData) -> TagList:
        """Decode a list of tags from PDU data."""
        assert isinstance(pdu_data, PDUData)

        tag_list = TagList()
        while pdu_data.pduData:
            tag_list.append(Tag.decode(pdu_data))

        return tag_list

    def debug_contents(
        self,
        indent: int = 1,
        file: TextIO = sys.stderr,
        _ids: Optional[_List[_Any]] = None,
    ) -> None:
        for i, tag in enumerate(self.tagList):
            file.write("%s[%d] %r'\n" % ("    " * indent, i, tag))


@bacpypes_debugging
class ElementMetaclass(type):
    """
    Amazing documentation here.
    """

    _debug: Callable[..., None]
    _type_signatures: Dict[FrozenSet[Tuple[str, _Any]], type] = {}
    _signature_parameters = (
        "_context",
        "_optional",
        "_low_limit",
        "_high_limit",
        "_length",
        "_encoding",
        "_max_length",
        "_min_length",
        # "_prototype",  # reserved for fixed length arrays
    )

    def __new__(
        cls: _Any,
        clsname: str,
        superclasses: Tuple[type, ...],
        attributedict: Dict[str, _Any],
    ) -> ElementMetaclass:
        if _debug:
            ElementMetaclass._debug(
                "ElementMetaclass.__new__ %r %r %r %r",
                cls,
                clsname,
                superclasses,
                attributedict,
            )

        return cast(
            ElementMetaclass, type.__new__(cls, clsname, superclasses, attributedict)
        )

    def __call__(cls, *args: _Any, **kwargs: _Any) -> Union[ElementMetaclass, Element]:
        if _debug:
            ElementMetaclass._debug(
                "ElementMetaclass.__call__ %r %r %r", cls, args, kwargs
            )
        assert issubclass(cls, Element)

        if kwargs:
            for k in kwargs:
                if k not in ElementMetaclass._signature_parameters:
                    raise TypeError(f"unexpected keyword argument: {k}")

            sig = frozenset({"cls": cls, **kwargs}.items())
            if _debug:
                ElementMetaclass._debug("    - sig: %r", sig)

            if sig in ElementMetaclass._type_signatures:
                new_type = ElementMetaclass._type_signatures[sig]
            else:
                # new_type = type(cls.__name__ + "!", cls.__mro__, kwargs)
                new_type = type(cls.__name__, cls.__mro__, kwargs)

                # keep the qualified name, a nested type like RouterEntry.Status
                # is still RouterEntry.Status with a context tag
                new_type.__qualname__ = cls.__qualname__

                # save the signature
                cast(Element, new_type)._signature = sig

                # save the signature parameters in the class
                for k, v in kwargs.items():
                    setattr(new_type, k, v)

                ElementMetaclass._type_signatures[sig] = new_type
            if _debug:
                ElementMetaclass._debug("    - new_type: %r", new_type)
        else:
            if _debug:
                ElementMetaclass._debug("    - vanilla")
            new_type = cls

        if args:
            if not isinstance(args[0], new_type):
                if _debug:
                    ElementMetaclass._debug("    - casting call: %r", new_type)
                args = (new_type.cast(args[0]),)  # type: ignore[attr-defined]
                if _debug:
                    ElementMetaclass._debug("    - args: %r", args)
            return cast(Element, type.__call__(new_type, *args))
        else:
            return cast(Element, new_type)


@bacpypes_debugging
class ElementInterface:
    """
    Amazing documentation here.
    """

    _debug: Callable[..., None]
    _signature: FrozenSet[Tuple[str, _Any]] = frozenset()
    _optional: Optional[bool] = None
    _context: Optional[int] = None

    @classmethod
    def get_attribute(cls, getter: Callable[[], _Any]) -> _Any:
        if _debug:
            ElementInterface._debug("ElementInterface.get_attribute %r %r", cls, getter)
        return getter()

    @classmethod
    def set_attribute(
        cls, getter: Callable[[], _Any], setter: Callable[[_Any], None], value: _Any
    ) -> None:
        if _debug:
            ElementInterface._debug(
                "ElementInterface.set_attribute %r %r %r %r", cls, getter, setter, value
            )

        if cls._optional and value is None:
            # None is accepted for optional elements
            pass
        elif type(value) is not cls:
            # make sure the object type is preserved
            value = cls.cast(value)

        # pass along the value change
        setter(value)

    @classmethod
    def cast(cls: type, arg: _Any) -> _Any:
        """Return True if arg is valid value for the class."""
        raise NotImplementedError(f"cast() not implemented: {cls}")

    @classmethod
    async def read_property(
        cls, getter: Optional[Callable[[], _Any]], index: Optional[int] = None
    ) -> _Any:
        if _debug:
            ElementInterface._debug(
                "ElementInterface.read_property %r %r %r", cls, getter, index
            )
        if index is not None:
            raise PropertyError("propertyIsNotAnArray")
        if not getter:
            raise PropertyError("readAccessDenied")

        # get the value, wait for it if necessary
        value = getter()
        if _debug:
            ElementInterface._debug("    - value: %r", value)
        if inspect.isawaitable(value):
            if _debug:
                ElementInterface._debug("    - awaitable")
            value = await value

        return value

    @classmethod
    async def write_property(
        cls,
        getter: Callable[[], _Any],
        setter: Optional[Callable[[_Any], _Any]],
        value: _Any,
        index: Optional[int] = None,
        priority: Optional[int] = None,
    ) -> None:
        if _debug:
            ElementInterface._debug(
                "ElementInterface.write_property %r %r %r %r %r %r",
                cls,
                getter,
                setter,
                value,
                index,
                priority,
            )
        if index is not None:
            raise PropertyError("propertyIsNotAnArray")
        if not setter:
            raise PropertyError("writeAccessDenied")
        if priority is not None:
            if _debug:
                ElementInterface._debug("    - priority is ignored")

        # set the value, wait for it if necessary
        fn_result = setter(value)
        if _debug:
            ElementInterface._debug("    - fn_result: %r", fn_result)
        if inspect.isawaitable(fn_result):
            if _debug:
                ElementInterface._debug("    - awaitable")
            await fn_result

    def encode(self) -> TagList:
        """Encode the element as a tag list."""
        if _debug:
            ElementInterface._debug("encode")
        raise NotImplementedError

    @classmethod
    def decode(cls, tag_list: TagList) -> ElementInterface:
        """Decode an element from a tag list."""
        if _debug:
            ElementInterface._debug("decode %r %r", cls, tag_list)
        raise NotImplementedError


class Element(ElementInterface, metaclass=ElementMetaclass):
    pass


@bacpypes_debugging
class Atomic(Element):
    """
    Amazing documentation here.
    """

    _debug: Callable[..., None]
    _value: _Any = None

    def __init__(
        self,
        *args: _Any,
        _optional: Optional[bool] = None,
        _context: Optional[int] = None,
        **kwargs: _Any,
    ) -> None:
        if _debug:
            Atomic._debug("Atomic.__init__ %r %r", args, kwargs)

        # handy reference
        self._value = args[0] if args else None


@bacpypes_debugging
class Null(Atomic, tuple):
    """
    Amazing documentation here.
    """

    _debug: Callable[..., None]

    @classmethod
    def cast(cls: type, arg: _Any) -> _Any:
        """Return True if arg is valid value for the class."""
        if isinstance(arg, (tuple, list)):
            if len(arg) != 0:
                raise ValueError()
        elif isinstance(arg, str):
            if arg.lower() != "null":
                raise ValueError()
        else:
            raise TypeError()

        return ()

    def encode(self) -> TagList:
        """Encode a null element as a tag list."""
        if _debug:
            ElementInterface._debug("Null.encode")

        tag: Tag
        if self._context is None:
            tag = ApplicationTag(TagNumber.null, b"")
        else:
            tag = ContextTag(self._context, b"")
        if _debug:
            ElementInterface._debug(f"    - tag: {tag}")

        return TagList([tag])

    @classmethod
    def decode(cls, tag_list: TagList) -> Null:
        """Decode an element from a tag list."""
        if _debug:
            ElementInterface._debug("Null.decode %r", tag_list)

        tag: Optional[Tag] = tag_list.pop()
        if not tag:
            raise InvalidTag("empty tag list")
        if tag.tag_class == TagClass.application:
            if cls._context is not None:
                raise InvalidTag(f"null context tag {cls._context} expected")
            if tag.tag_number != TagNumber.null:
                raise InvalidTag("null application tag required")
        elif tag.tag_class == TagClass.context:
            if cls._context is None:
                raise InvalidTag("null application tag required")
            if tag.tag_number != cls._context:
                raise InvalidTag("mismatched context")
        else:
            raise InvalidTag("unexpected opening/closing tag")
        if len(tag.tag_data) != 0:
            raise InvalidTag("invalid tag length")

        # return an instance of this thing
        return cls(())


@bacpypes_debugging
class Boolean(Atomic, int):
    """
    Note that this is a subclass of the int built-in type, bool cannot be.
    """

    _debug: Callable[..., None]

    def __init__(
        self,
        *args: bool,
        _optional: Optional[bool] = None,
        _context: Optional[int] = None,
    ) -> None:
        if _debug:
            Boolean._debug("Boolean.__init__ %r", args)

        if args:
            if isinstance(args[0], bool):
                pass
            elif isinstance(args[0], int):
                if args[0] not in (0, 1):
                    raise ValueError()
            else:
                raise TypeError()

        super().__init__(*args)

    @classmethod
    def cast(cls: type, arg: _Any) -> _Any:
        """Return True if arg is valid value for the class."""
        if _debug:
            Boolean._debug("Boolean.cast %r", arg)

        if isinstance(arg, bool):
            pass
        elif isinstance(arg, int):
            arg = bool(arg)
        elif isinstance(arg, str):
            arg = arg.lower()
            if arg in ("1", "set", "true"):
                arg = True
            elif arg in ("0", "reset", "false"):
                arg = False
            else:
                raise ValueError()
        else:
            raise TypeError()

        return arg

    def encode(self) -> TagList:
        """Encode a null element as a tag list."""
        if _debug:
            Boolean._debug("Boolean.encode")

        tag: Tag
        if self._context is None:
            tag = Tag(TagClass.application, TagNumber.boolean, int(self), b"")
        else:
            tag = ContextTag(self._context, bytes([int(self)]))
        if _debug:
            Boolean._debug(f"    - tag: {tag}")

        return TagList([tag])

    @classmethod
    def decode(cls, tag_list: TagList) -> Boolean:
        """Decode an element from a tag list."""
        if _debug:
            Boolean._debug("Boolean.decode %r", tag_list)

        tag: Optional[Tag] = tag_list.pop()
        if not tag:
            raise InvalidTag("empty tag list")
        if tag.tag_class == TagClass.application:
            if cls._context is not None:
                raise InvalidTag(f"boolean context tag {cls._context} expected")
            if tag.tag_number != TagNumber.boolean:
                raise InvalidTag("boolean application tag expected")
            value = bool(tag.tag_lvt)
        elif tag.tag_class == TagClass.context:
            if cls._context is None:
                raise InvalidTag("boolean application tag expected")
            if tag.tag_number != cls._context:
                raise InvalidTag("mismatched context")
            if len(tag.tag_data) != 1:
                raise InvalidTag("invalid tag length")
            value = bool(tag.tag_data[0])
        else:
            raise InvalidTag("unexpected opening/closing tag")
        if _debug:
            Boolean._debug("    - value: %r", value)

        # return an instance of this thing
        return cls(value)


@bacpypes_debugging
class Unsigned(Atomic, int):
    """
    Amazing documentation here.
    """

    _debug: Callable[..., None]
    _base: Optional[int] = 0
    _low_limit: Optional[int] = None
    _high_limit: Optional[int] = None

    @classmethod
    def cast(cls: type, arg: _Any) -> _Any:
        """Return True if arg is valid value for the class."""
        if _debug:
            Unsigned._debug("Unsigned.cast %r", arg)

        if isinstance(arg, str):
            arg = int(arg, base=cls._base or 0)  # type: ignore[attr-defined]
        elif isinstance(arg, bool) or (not isinstance(arg, int)):
            raise TypeError()

        if arg < 0:
            raise ValueError("unsigned")

        low_limit = getattr(cls, "_low_limit", None)
        if (low_limit is not None) and (arg < low_limit):
            raise ValueError("low limit")

        high_limit = getattr(cls, "_high_limit", None)
        if (high_limit is not None) and (arg > high_limit):
            raise ValueError("high limit")

        return arg

    def encode(self) -> TagList:
        """Encode an unsigned element as a tag list."""
        if _debug:
            Unsigned._debug("Unsigned.encode")

        # the smallest number of octets, at least one, big-endian; this
        # supports values larger than 32 bits (Unsigned64)
        data = bytearray(self.to_bytes(max(1, (self.bit_length() + 7) // 8), "big"))
        if _debug:
            Unsigned._debug("    - data: %r", data)

        tag: Tag
        if self._context is None:
            tag = ApplicationTag(TagNumber.unsigned, data)
        else:
            tag = ContextTag(self._context, data)
        if _debug:
            Unsigned._debug(f"    - tag: {tag}")

        return TagList([tag])

    @classmethod
    def decode(cls, tag_list: TagList) -> Unsigned:
        """Decode an unsigned element from a tag list."""
        if _debug:
            Unsigned._debug("Unsigned.decode %r", tag_list)

        tag: Optional[Tag] = tag_list.pop()
        if not tag:
            raise InvalidTag("unsigned application tag expected")
        if tag.tag_class == TagClass.application:
            if cls._context is not None:
                raise InvalidTag(f"unsigned context tag {cls._context} expected")
            if tag.tag_number != TagNumber.unsigned:
                raise InvalidTag("unsigned application tag expected")
        elif tag.tag_class == TagClass.context:
            if cls._context is None:
                raise InvalidTag("unsigned application tag expected")
            if tag.tag_number != cls._context:
                raise InvalidTag("mismatched context")
        else:
            raise InvalidTag("unexpected opening/closing tag")
        if len(tag.tag_data) < 1:
            raise InvalidTag("invalid tag length")

        # get the data
        value = 0
        for c in tag.tag_data:
            value = (value << 8) + c
        if _debug:
            Unsigned._debug("    - value: %r", value)

        # return an instance of this thing
        return cls(value)


class Unsigned8(Unsigned):
    """
    Amazing documentation here.
    """

    _high_limit = 255


class Unsigned16(Unsigned):
    """
    Amazing documentation here.
    """

    _high_limit = 65535


class Unsigned32(Unsigned):
    """
    Unsigned32 ::= Unsigned (0..4294967295)
    """

    _high_limit = 4294967295


class Unsigned64(Unsigned):
    """
    Unsigned64 ::= Unsigned (0..18446744073709551615)
    """

    _high_limit = 18446744073709551615


@bacpypes_debugging
class Integer(Atomic, int):
    """
    Amazing documentation here.
    """

    _debug: Callable[..., None]
    _base: Optional[int] = 0
    _low_limit: Optional[int] = None
    _high_limit: Optional[int] = None

    @classmethod
    def cast(cls: type, arg: _Any) -> _Any:
        """Return True if arg is valid value for the class."""
        if _debug:
            Integer._debug("Integer.cast %r", arg)

        if isinstance(arg, str):
            arg = int(arg, base=cls._base or 0)  # type: ignore[attr-defined]
        elif isinstance(arg, bool) or (not isinstance(arg, int)):
            raise TypeError()

        low_limit = getattr(cls, "_low_limit", None)
        if (low_limit is not None) and (arg < low_limit):
            raise ValueError("low limit")

        high_limit = getattr(cls, "_high_limit", None)
        if (high_limit is not None) and (arg > high_limit):
            raise ValueError("high limit")

        return arg

    def encode(self) -> TagList:
        """Encode an integer as a tag list."""
        if _debug:
            Integer._debug("Integer.encode")

        # use the smallest number of bytes that keeps the sign, the value
        # is not limited to 32 bits and decode() accepts any length
        magnitude = ~self if self < 0 else self
        data = bytearray(
            int(self).to_bytes((magnitude.bit_length() + 8) // 8, "big", signed=True)
        )

        tag: Tag
        if self._context is None:
            tag = ApplicationTag(TagNumber.integer, data)
        else:
            tag = ContextTag(self._context, data)
        if _debug:
            Integer._debug(f"    - tag: {tag}")

        return TagList([tag])

    @classmethod
    def decode(cls, tag_list: TagList) -> Integer:
        """Decode an integer from a tag list."""
        if _debug:
            Integer._debug("Integer.decode %r", tag_list)

        tag: Optional[Tag] = tag_list.pop()
        if _debug:
            Integer._debug("    - tag: %r %r", tag, tag.tag_data if tag else None)

        if not tag:
            raise InvalidTag("integer application tag expected")
        if tag.tag_class == TagClass.application:
            if cls._context is not None:
                raise InvalidTag(f"integer context tag {cls._context} expected")
            if tag.tag_number != TagNumber.integer:
                raise InvalidTag("integer application tag expected")
        elif tag.tag_class == TagClass.context:
            if cls._context is None:
                raise InvalidTag("integer application tag expected")
            if tag.tag_number != cls._context:
                raise InvalidTag("mismatched context")
        else:
            raise InvalidTag("unexpected opening/closing tag")
        if len(tag.tag_data) < 1:
            raise InvalidTag("invalid tag length")

        # get the data
        value = tag.tag_data[0]
        if (value & 0x80) != 0:
            value = (-1 << 8) | value
        for c in tag.tag_data[1:]:
            value = (value << 8) | c
        if _debug:
            Unsigned._debug("    - value: %r", value)

        # return an instance of this thing
        return cls(value)


class Integer16(Integer):
    """
    Integer16 ::= INTEGER (-32768..32767)
    """

    _low_limit = -32768
    _high_limit = 32767


class Integer32(Integer):
    """
    Integer32 ::= INTEGER (-2147483648..2147483647)
    """

    _low_limit = -2147483648
    _high_limit = 2147483647


@bacpypes_debugging
class Real(Atomic, float):
    """
    Amazing documentation here.
    """

    _debug: Callable[..., None]
    _low_limit: Optional[float] = None
    _high_limit: Optional[float] = None

    @classmethod
    def cast(cls: type, arg: _Any) -> _Any:
        """Return True if arg is valid value for the class."""
        if _debug:
            Real._debug("Real.cast %r", arg)

        if isinstance(arg, str):
            arg = float(arg)
        elif isinstance(arg, int):
            arg = float(arg)
        elif not isinstance(arg, float):
            raise TypeError()

        low_limit = getattr(cls, "_low_limit", None)
        if (low_limit is not None) and (arg < low_limit):
            raise ValueError("low limit exceeded")

        high_limit = getattr(cls, "_high_limit", None)
        if (high_limit is not None) and (arg > high_limit):
            raise ValueError("high limit exceeded")

        return arg

    def encode(self) -> TagList:
        """Encode a real as a tag list."""
        if _debug:
            Real._debug("Real.encode")

        data = struct.pack(">f", self)

        tag: Tag
        if self._context is None:
            tag = ApplicationTag(TagNumber.real, data)
        else:
            tag = ContextTag(self._context, data)
        if _debug:
            Real._debug(f"    - tag: {tag}")

        return TagList([tag])

    @classmethod
    def decode(cls, tag_list: TagList) -> Real:
        """Decode a real from a tag list."""
        if _debug:
            Real._debug("Real.decode %r", tag_list)

        tag: Optional[Tag] = tag_list.pop()
        if not tag:
            raise InvalidTag("real application tag expected")
        if tag.tag_class == TagClass.application:
            if cls._context is not None:
                raise InvalidTag(f"real context tag {cls._context} expected")
            if tag.tag_number != TagNumber.real:
                raise InvalidTag(f"real application tag expected, saw {tag.tag_number}")
        elif tag.tag_class == TagClass.context:
            if cls._context is None:
                raise InvalidTag("real application tag expected")
            if tag.tag_number != cls._context:
                raise InvalidTag("mismatched context")
        else:
            raise InvalidTag("unexpected opening/closing tag")
        if len(tag.tag_data) < 4:
            raise InvalidTag("invalid tag length")

        # get the data
        value = struct.unpack(">f", tag.tag_data)[0]
        if _debug:
            Real._debug("    - value: %r", value)

        # return an instance of this thing
        return cls(value)


class Double(Real):
    """
    Amazing documentation here.
    """

    def encode(self) -> TagList:
        """Encode a double as a tag list."""
        if _debug:
            Double._debug("Double.encode")

        data = struct.pack(">d", self)

        tag: Tag
        if self._context is None:
            tag = ApplicationTag(TagNumber.double, data)
        else:
            tag = ContextTag(self._context, data)
        if _debug:
            Double._debug(f"    - tag: {tag}")

        return TagList([tag])

    @classmethod
    def decode(cls, tag_list: TagList) -> Double:
        """Decode a double from a tag list."""
        if _debug:
            Double._debug("Double.decode %r", tag_list)

        tag: Optional[Tag] = tag_list.pop()
        if not tag:
            raise InvalidTag("double application tag expected")
        if tag.tag_class == TagClass.application:
            if cls._context is not None:
                raise InvalidTag(f"double context tag {cls._context} expected")
            if tag.tag_number != TagNumber.double:
                raise InvalidTag("double application tag expected")
        elif tag.tag_class == TagClass.context:
            if cls._context is None:
                raise InvalidTag("double application tag expected")
            if tag.tag_number != cls._context:
                raise InvalidTag("mismatched context")
        else:
            raise InvalidTag("unexpected opening/closing tag")
        if len(tag.tag_data) < 8:
            raise InvalidTag("invalid tag length")

        # get the data
        value = struct.unpack(">d", tag.tag_data)[0]
        if _debug:
            Double._debug("    - value: %r", value)

        # return an instance of this thing
        return cls(value)


@bacpypes_debugging
class OctetString(Atomic, bytes):
    """
    Amazing documentation here.
    """

    _debug: Callable[..., None]
    _min_length: Optional[int]
    _max_length: Optional[int]

    @classmethod
    def cast(cls: type, arg: _Any) -> _Any:
        """Return True if arg is valid value for the class."""
        if _debug:
            OctetString._debug("OctetString.cast %r", arg)
        if not isinstance(arg, (bytes, bytearray)):
            raise TypeError("bytes or bytearray expected")

        min_length = getattr(cls, "_min_length", None)
        if (min_length is not None) and (len(arg) < min_length):
            raise ValueError(
                f"{cls.__name__} minimum length {min_length}, got {len(arg)}"
            )

        max_length = getattr(cls, "_max_length", None)
        if (max_length is not None) and (len(arg) > max_length):
            raise ValueError(
                f"{cls.__name__} maximum length {max_length}, got {len(arg)}"
            )

        return arg

    def encode(self) -> TagList:
        """Encode an octet string as a tag list."""
        if _debug:
            OctetString._debug("OctetString.encode")

        # strip off any class identity and just get the data
        data = bytes(self)

        tag: Tag
        if self._context is None:
            tag = ApplicationTag(TagNumber.octetString, data)
        else:
            tag = ContextTag(self._context, data)
        if _debug:
            OctetString._debug(f"    - tag: {tag}")

        return TagList([tag])

    @classmethod
    def decode(cls, tag_list: TagList) -> OctetString:  # type: ignore[override]
        """
        Decode an octet string from a tag.  Note that this overrides the
        bytes.decode() function, which can be called by bytes.decode(obj,...).
        """
        if _debug:
            OctetString._debug("OctetString.decode %r", tag_list)

        tag: Optional[Tag] = tag_list.pop()
        if not tag:
            raise InvalidTag("octet string application tag expected")
        if tag.tag_class == TagClass.application:
            if cls._context is not None:
                raise InvalidTag(f"octet string context tag {cls._context} expected")
            if tag.tag_number != TagNumber.octetString:
                raise InvalidTag("octet string application tag expected")
        elif tag.tag_class == TagClass.context:
            if cls._context is None:
                raise InvalidTag("octet string application tag expected")
            if tag.tag_number != cls._context:
                raise InvalidTag("mismatched context")
        else:
            raise InvalidTag("unexpected opening/closing tag")

        # return an instance of this thing
        return cls(tag.tag_data)


@bacpypes_debugging
class CharacterString(Atomic, str):
    """
    Amazing documentation here.
    """

    _debug: Callable[..., None]
    _encoding: int = 0
    _min_length: Optional[int]
    _max_length: Optional[int]

    @classmethod
    def cast(cls: type, arg: _Any) -> _Any:
        """Return True if arg is valid value for the class."""
        if _debug:
            CharacterString._debug("CharacterString.cast %r", arg)
        if not isinstance(arg, str):
            raise TypeError("string expected")

        min_length = getattr(cls, "_min_length", None)
        if (min_length is not None) and (len(arg) < min_length):
            raise ValueError(
                f"{cls.__name__} minimum length {min_length}, got {len(arg)}"
            )

        max_length = getattr(cls, "_max_length", None)
        if (max_length is not None) and (len(arg) > max_length):
            raise ValueError(
                f"{cls.__name__} maximum length {max_length}, got {len(arg)}"
            )

        return arg

    def encode(self) -> TagList:  # type: ignore[override]
        """
        Encode the character string as a tag.  Note that this overrides the
        str.encode() function, which can be called by str.encode(obj,...).
        """
        if _debug:
            CharacterString._debug("CharacterString.encode")

        # start with the encoding
        data = bytes([self._encoding])

        # encode the value
        if self._encoding == 0:
            data += str.encode(self, "utf-8", "strict")
        elif self._encoding == 3:
            data += str.encode(self, "utf_32be")
        elif self._encoding == 4:
            data += str.encode(self, "utf_16be")
        elif self._encoding == 5:
            data += str.encode(self, "latin_1")
        else:
            raise ValueError(f"unknown encoding: {self._encoding}")

        tag: Tag
        if self._context is None:
            tag = ApplicationTag(TagNumber.characterString, data)
        else:
            tag = ContextTag(self._context, data)
        if _debug:
            CharacterString._debug(f"    - tag: {tag}")

        return TagList([tag])

    @classmethod
    def decode(cls, tag_list: TagList) -> CharacterString:
        """Decode a character string from a tag."""
        if _debug:
            CharacterString._debug("CharacterString.decode %r", tag_list)

        tag: Optional[Tag] = tag_list.pop()
        if not tag:
            raise InvalidTag("character string application tag expected")
        if tag.tag_class == TagClass.application:
            if cls._context is not None:
                raise InvalidTag(
                    f"character string context tag {cls._context} expected"
                )
            if tag.tag_number != TagNumber.characterString:
                raise InvalidTag("character string application tag expected")
        elif tag.tag_class == TagClass.context:
            if cls._context is None:
                raise InvalidTag("character string application tag expected")
            if tag.tag_number != cls._context:
                raise InvalidTag("mismatched context")
        else:
            raise InvalidTag("unexpected opening/closing tag")
        if len(tag.tag_data) < 1:
            raise InvalidTag("invalid tag length")

        # extract the encoding
        encoding = tag.tag_data[0]
        data = bytes(tag.tag_data[1:])

        if encoding not in (0, 3, 4, 5):
            if _debug:
                CharacterString._debug("    - unknowing encoding: %r", encoding)
            encoding = 0

        # decode the data
        if encoding == 0:
            try:
                value = bytes.decode(data, "utf-8", "strict")
            except UnicodeDecodeError:
                # Wrong encoding... trying with latin-1 as
                # we probably face a Windows software encoding issue
                try:
                    value = bytes.decode(data, "latin-1")
                except UnicodeDecodeError:
                    raise
        elif encoding == 3:
            value = bytes.decode(data, "utf_32be")
        elif encoding == 4:
            value = bytes.decode(data, "utf_16be")
        elif encoding == 5:
            value = bytes.decode(data, "latin_1")
        if _debug:
            CharacterString._debug("    - value: %r", value)

        # most of the time the encoding matches
        if encoding == cls._encoding:
            return cls(value)

        # build a new class, preserving this cls attributes
        kwargs: Dict[str, _Any] = {"_encoding": encoding}
        optional = getattr(cls, "_optional", None)
        if optional is not None:
            kwargs["_optional"] = optional
        context = getattr(cls, "_context", None)
        if context is not None:
            kwargs["_context"] = context
        min_length = getattr(cls, "_min_length", None)
        if min_length is not None:
            kwargs["_min_length"] = min_length
        min_length = getattr(cls, "_min_length", None)
        if min_length is not None:
            kwargs["_min_length"] = min_length
        if _debug:
            CharacterString._debug("    - new class: %r", kwargs)

        # return an instance of this thing
        return cls(value, **kwargs)


@bacpypes_debugging
class BitStringMetaclass(ElementMetaclass):
    """
    Builds the bit name map of a BitString subclass.  Each public integer
    class attribute names a bit, the attribute name is turned into its ASN.1
    form (``inAlarm`` becomes ``in-alarm``) and ``_asn1_overrides`` supplies
    names that cannot be derived that way.  The highest named bit sets
    ``_bitstring_length``, the shortest a value of the class can be.

    Calling the class passes the argument through ``cast()`` first.
    """

    _debug: Callable[..., None]

    def __new__(
        cls: _Any,
        clsname: str,
        superclasses: Tuple[type, ...],
        attributedict: Dict[str, _Any],
    ) -> BitStringMetaclass:
        if _debug:
            BitStringMetaclass._debug(
                "BitStringMetaclass.__new__ %r %r %r %r",
                cls,
                clsname,
                superclasses,
                attributedict,
            )

        # start with an empty enumeration map
        _bitstring_names: Dict[str, int] = {}
        _bitstring_length: int = 0

        # include the maps we've already built
        for supercls in reversed(superclasses):
            if hasattr(supercls, "_bitstring_names"):
                _bitstring_names.update(supercls._bitstring_names)  # type: ignore[attr-defined]
            if hasattr(supercls, "_bitstring_length"):
                _bitstring_length = max(_bitstring_length, supercls._bitstring_length)  # type: ignore[attr-defined]

        # look for integer properties
        for attr, value in attributedict.items():
            if (not attr.startswith("_")) and isinstance(value, int):
                split_attr = attr_to_asn1(attr)
                # _bitstring_names[attr] = value
                _bitstring_names[split_attr] = value

        # standard names that cannot be derived from the attribute name, like
        # 'priority-3', are provided as {bit: name}
        for bit, bit_name in attributedict.get("_asn1_overrides", {}).items():
            derived_names = [k for k, v in _bitstring_names.items() if v == bit]
            if not derived_names:
                raise ValueError(f"{clsname}._asn1_overrides: no bit {bit}")
            for k in derived_names:
                del _bitstring_names[k]
            _bitstring_names[bit_name] = bit

        # compute the length
        if _bitstring_names:
            min_length = max(_bitstring_names.values()) + 1
            _bitstring_length = max(_bitstring_length, min_length)

        # add special attributes to the class
        attributedict["_bitstring_names"] = _bitstring_names
        attributedict["_bitstring_length"] = _bitstring_length
        if _debug:
            BitStringMetaclass._debug("    - _bitstring_names: %r", _bitstring_names)
            BitStringMetaclass._debug("    - _bitstring_length: %r", _bitstring_length)

        new_class = cast(
            BitStringMetaclass,
            super().__new__(cls, clsname, superclasses, attributedict),
        )
        if _debug:
            BitStringMetaclass._debug("    - new_class: %r", new_class)

        return new_class

    def __call__(cls, *args: _Any, **kwargs: _Any) -> BitString:
        if _debug:
            BitStringMetaclass._debug(
                "BitStringMetaclass.__call__(%s) %r %r", cls.__name__, args, kwargs
            )
        assert issubclass(cls, BitString)

        if args:
            args = (cls.cast(args[0]),)  # type: ignore[attr-defined]

        # continue with the ElementMetaclass
        new_obj = cast(BitString, super().__call__(*args, **kwargs))
        if _debug:
            BitStringMetaclass._debug("    - new_obj: %r", new_obj)

        # if this is a class, just return it
        if inspect.isclass(new_obj):
            if _debug:
                BitStringMetaclass._debug("    - it's a class")
            return cast(BitString, new_obj)

        # hideousness with lists
        list.__init__(new_obj, *args)

        return new_obj


@bacpypes_debugging
class BitString(Atomic, list, metaclass=BitStringMetaclass):
    """
    A BACnet bit string, stored as a list of 0's and 1's where index 0 is
    the first bit.  A subclass names its bits with integer class attributes:

    .. code-block:: python

        class StatusFlags(BitString):
            inAlarm = 0
            fault = 1
            overridden = 2
            outOfService = 3

    Bits can be read and written by position or by name, ``flags[1]`` and
    ``flags["fault"]`` are the same bit.  ``str()`` lists the names (or
    positions, for unnamed bits) of the bits that are set, separated by
    semicolons, like ``in-alarm;fault``.

    See ``cast()`` for the values the constructor accepts, and watch out
    for a list of only 0's and 1's, which is always taken as the bits
    themselves.
    """

    _debug: Callable[..., None]
    _bitstring_names: Dict[str, int] = {}
    _bitstring_length: int

    @classmethod
    def cast(cls: type, arg: _Any) -> _Any:
        """
        Turn the constructor argument into a list of 0's and 1's.  The
        argument is one of:

        * a list of only 0's and 1's, which are the bits themselves:
          ``StatusFlags([0, 1])`` sets bit 1, ``fault``
        * a list of the bits that are set, as names, integer positions, or
          positions as strings: ``StatusFlags(["in-alarm", 2])`` and
          ``StatusFlags(["0", "2"])`` set bits 0 and 2
        * a string of names or positions separated by semicolons:
          ``StatusFlags("in-alarm;2")``, and ``""`` for no bits set

        The first two overlap.  A list made entirely of the integers 0 and 1
        is always the bits themselves, so ``StatusFlags([1])`` is
        ``in-alarm`` (bit 0) but ``StatusFlags([2])`` is ``overridden``.  To
        give positions 0 and 1, use names, strings like ``["0", "1"]``, or
        the string ``"0;1"``.  Once any element is something other than the
        integer 0 or 1, every integer in the list is a position.

        The result is padded with 0's to the length of the named bits.  An
        unknown name or a negative position raises ``ValueError``.
        """
        if _debug:
            BitString._debug("BitString.cast %r", arg)
        assert issubclass(cls, BitString)

        # translate string or lists of strings and ints
        if isinstance(arg, list):
            arg_list = arg
        elif isinstance(arg, str):
            if not arg:
                arg_list = []
            else:
                arg_list = arg.split(";")
        else:
            raise TypeError(
                f"{cls.__name__}: list or string expected, got {type(arg).__name__}"
            )
        if _debug:
            BitString._debug("    - arg_list: %r", arg_list)

        # look for just 0's and 1's or include bit numbers and named bits
        only_bits = all((bit == 0) or (bit == 1) for bit in arg_list)
        if not only_bits:
            bits = []
            for bit_name in arg_list:
                if bit_name in cls._bitstring_names:
                    bit_value = cls._bitstring_names[bit_name]
                elif isinstance(bit_name, int):
                    bit_value = bit_name
                else:
                    try:
                        bit_value = int(bit_name, base=0)
                    except (TypeError, ValueError):
                        raise ValueError(
                            f"{cls.__name__}: unknown bit name {bit_name!r}"
                        ) from None
                if bit_value < 0:
                    raise ValueError(
                        f"{cls.__name__}: negative bit position {bit_value}"
                    )
                bits.append(bit_value)

            bit_list = [0] * (max(bits) + 1)
            for bit_value in bits:
                bit_list[bit_value] = 1

            arg_list = bit_list

        # extend it to make sure it includes the named bits
        bitstring_length = getattr(cls, "_bitstring_length", 0)
        if len(arg_list) < bitstring_length:
            arg_list.extend([0] * (bitstring_length - len(arg_list)))

        return arg_list

    def __getitem__(self, item: Union[int, str]) -> int:  # type: ignore[override]
        if _debug:
            BitString._debug("BitString.__getitem__ %r", item)

        if isinstance(item, int):
            pass
        elif isinstance(item, str):
            item = self._bitstring_names[item]

        return cast(int, super().__getitem__(item))

    def __setitem__(self, item: Union[int, str], value: int) -> None:  # type: ignore[override]
        if _debug:
            BitString._debug("BitString.__setitem__ %r %r", item, value)

        if isinstance(item, int):
            pass
        elif isinstance(item, str):
            item = self._bitstring_names[item]

        super().__setitem__(item, value)

    def __str__(self) -> str:
        bit_names = {v: k for k, v in self._bitstring_names.items()}

        bits_set = []
        for bit_number, bit in enumerate(self):
            if bit:
                bits_set.append(bit_names.get(bit_number, str(bit_number)))

        return ";".join(bits_set)

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__}: {str(self)}>"

    def encode(self) -> TagList:
        """Encode an octet string as a tag list."""
        if _debug:
            BitString._debug("BitString.encode")

        # compute the unused bits to fill out the string
        _, used = divmod(len(self), 8)
        unused = used and (8 - used) or 0

        # start with the number of unused bits
        data = bytearray([unused])

        # build and append each packed octet
        bits = self + [0] * unused
        for i in range(0, len(bits), 8):
            x = 0
            for j in range(0, 8):
                x |= bits[i + j] << (7 - j)
            data.append(x)

        tag: Tag
        if self._context is None:
            tag = ApplicationTag(TagNumber.bitString, data)
        else:
            tag = ContextTag(self._context, data)
        if _debug:
            BitString._debug(f"    - tag: {tag}")

        return TagList([tag])

    @classmethod
    def decode(cls, tag_list: TagList) -> BitString:
        """
        Decode a bit string from a tag.  Note that this overrides the
        bytes.decode() function, which can be called by bytes.decode(obj,...).
        """
        if _debug:
            BitString._debug("BitString.decode %r", tag_list)

        tag: Optional[Tag] = tag_list.pop()
        if not tag:
            raise InvalidTag("bit string application tag expected")
        if tag.tag_class == TagClass.application:
            if cls._context is not None:
                raise InvalidTag(f"bit string context tag {cls._context} expected")
            if tag.tag_number != TagNumber.bitString:
                raise InvalidTag("bit string application tag expected")
        elif tag.tag_class == TagClass.context:
            if cls._context is None:
                raise InvalidTag("bit string application tag expected")
            if tag.tag_number != cls._context:
                raise InvalidTag("mismatched context")
        else:
            raise InvalidTag("unexpected opening/closing tag")

        tag_data = bytearray(tag.tag_data)

        # extract the number of unused bits
        unused = tag_data[0]

        # extract the data
        data = []
        for x in tag_data[1:]:
            for i in range(8):
                if (x & (1 << (7 - i))) != 0:
                    data.append(1)
                else:
                    data.append(0)

        # trim off the unused bits
        if unused:
            value = data[:-unused]
        else:
            value = data

        # return an instance of this thing
        return cls(value)


@bacpypes_debugging
class EnumeratedMetaclass(ElementMetaclass):
    """
    Amazing documentation here.
    """

    _debug: Callable[..., None]

    def __new__(
        cls: _Any,
        clsname: str,
        superclasses: Tuple[type, ...],
        attributedict: Dict[str, _Any],
    ) -> EnumeratedMetaclass:
        if _debug:
            EnumeratedMetaclass._debug(
                "EnumeratedMetaclass.__new__ %r %r %r %r",
                cls,
                clsname,
                superclasses,
                attributedict,
            )

        # start with an empty enumeration map
        _enum_map: Dict[str, int] = {}
        _attr_map: Dict[int, str] = {}
        _asn1_map: Dict[int, str] = {}

        # include the maps we've already built
        for supercls in reversed(superclasses):
            if hasattr(supercls, "_enum_map"):
                _enum_map.update(supercls._enum_map)  # type: ignore[attr-defined]
            if hasattr(supercls, "_attr_map"):
                _attr_map.update(supercls._attr_map)  # type: ignore[attr-defined]
            if hasattr(supercls, "_asn1_map"):
                _asn1_map.update(supercls._asn1_map)  # type: ignore[attr-defined]

        # look for integer properties
        for attr, value in attributedict.items():
            if (not attr.startswith("_")) and isinstance(value, int):
                split_attr = attr_to_asn1(attr)
                _enum_map[split_attr] = value
                _enum_map[attr] = value
                _attr_map[value] = attr
                _asn1_map[value] = split_attr

        # standard names that cannot be derived from the attribute name, like
        # 'performing-a-backup', are provided as {value: name}
        for value, asn1_name in attributedict.get("_asn1_overrides", {}).items():
            if value not in _attr_map:
                raise ValueError(f"{clsname}._asn1_overrides: no enumeration {value}")
            split_attr = _asn1_map[value]
            if (split_attr != _attr_map[value]) and (
                _enum_map.get(split_attr) == value
            ):
                del _enum_map[split_attr]
            _enum_map[asn1_name] = value
            _asn1_map[value] = asn1_name

        # add this special attribute to the class
        attributedict["_enum_map"] = _enum_map
        attributedict["_attr_map"] = _attr_map
        attributedict["_asn1_map"] = _asn1_map
        if _debug:
            EnumeratedMetaclass._debug("    - _enum_map: %r", _enum_map)

        # build the class
        new_class = cast(
            EnumeratedMetaclass,
            super().__new__(cls, clsname, superclasses, attributedict),
        )

        return new_class

    def __call__(cls, *args: _Any, **kwargs: _Any) -> Enumerated:
        if _debug:
            EnumeratedMetaclass._debug(
                "EnumeratedMetaclass.__call__ %r %r", args, kwargs
            )
        assert issubclass(cls, Enumerated)

        # look up the string or interpret it as an int
        if args and isinstance(args[0], str):
            if args[0] in cls._enum_map:  # type: ignore[attr-defined]
                args = (cls._enum_map[args[0]],)  # type: ignore[attr-defined]
            else:
                try:
                    args = (int(args[0], base=0),)
                except ValueError:
                    raise ValueError(args[0])
        if _debug:
            EnumeratedMetaclass._debug("    - args: %r", args)

        # continue with the ElementMetaclass
        return cast(Enumerated, super().__call__(*args, **kwargs))


@bacpypes_debugging
class Enumerated(Atomic, int, metaclass=EnumeratedMetaclass):
    """
    Amazing documentation here.
    """

    _debug: Callable[..., None]
    _enum_map: Dict[str, int] = {}
    _attr_map: Dict[int, str]
    _asn1_map: Dict[int, str]
    _low_limit: int = 0
    _high_limit: Optional[int] = None

    @classmethod
    def cast(cls: type, arg: _Any) -> _Any:
        """Return True if arg is valid value for the class."""
        if _debug:
            Enumerated._debug("Enumerated.cast %r", arg)
        assert issubclass(cls, Enumerated)

        if isinstance(arg, str):
            if arg in cls._enum_map:
                arg = cls._enum_map[arg]
            else:
                try:
                    arg = int(arg, base=0)
                except ValueError:
                    raise ValueError(arg)
        elif isinstance(arg, int):
            pass
        else:
            raise TypeError()
        if _debug:
            Enumerated._debug("    - arg: %r", arg)

        low_limit = getattr(cls, "_low_limit", None)
        if (low_limit is not None) and (arg < low_limit):
            raise ValueError("low limit exceeded")

        high_limit = getattr(cls, "_high_limit", None)
        if (high_limit is not None) and (arg > high_limit):
            raise ValueError("high limit exceeded")

        return arg

    @property
    def attr(self) -> str:
        return self._attr_map.get(self, str(self._value))

    @property
    def asn1(self) -> str:
        return self._asn1_map.get(self, str(self._value))

    def __str__(self) -> str:
        return self.asn1

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__}: {self.asn1}>"

    def encode(self) -> TagList:
        """Encode an enumerated element as a tag list."""
        if _debug:
            Enumerated._debug("Enumerated.encode")

        # pack the number
        data = bytearray(struct.pack(">L", self))
        if _debug:
            Enumerated._debug("    - data: %r", data)

        # reduce the value to the smallest number of octets
        while (len(data) > 1) and (data[0] == 0):
            del data[0]

        tag: Tag
        if self._context is None:
            tag = ApplicationTag(TagNumber.enumerated, data)
        else:
            tag = ContextTag(self._context, data)
        if _debug:
            Enumerated._debug(f"    - tag: {tag}")

        return TagList([tag])

    @classmethod
    def decode(cls, tag_list: TagList) -> Enumerated:
        """Decode an enumerated element from a tag list."""
        if _debug:
            Enumerated._debug("Enumerated.decode %r", tag_list)

        tag: Optional[Tag] = tag_list.pop()
        if not tag:
            raise InvalidTag("enumerated application tag expected")
        if tag.tag_class == TagClass.application:
            if cls._context is not None:
                raise InvalidTag(f"enumerated context tag {cls._context} expected")
            if tag.tag_number != TagNumber.enumerated:
                raise InvalidTag("enumerated application tag expected")
        elif tag.tag_class == TagClass.context:
            if cls._context is None:
                raise InvalidTag("enumerated application tag expected")
            if tag.tag_number != cls._context:
                raise InvalidTag("mismatched context")
        else:
            raise InvalidTag("unexpected opening/closing tag")
        if len(tag.tag_data) < 1:
            raise InvalidTag("invalid tag length")

        # get the data
        value = 0
        for c in tag.tag_data:
            value = (value << 8) + c
        if _debug:
            Enumerated._debug("    - value: %r", value)

        # return an instance of this thing
        return cls(value)


#
#   Date
#

_mm = r"(?P<month>0?[1-9]|1[0-4]|odd|even|255|[*])"
_dd = r"(?P<day>[0-3]?\d|last|odd|even|255|[*])"
_yy = r"(?P<year>\d{2}|255|[*])"
_yyyy = r"(?P<year>\d{4}|255|[*])"
_dow = r"(?P<dow>[1-7]|mon|tue|wed|thu|fri|sat|sun|255|[*])"

_special_mon = {"*": 255, "odd": 13, "even": 14, None: 255}
_special_mon_inv = {255: "*", 13: "odd", 14: "even"}

_special_day = {"*": 255, "last": 32, "odd": 33, "even": 34, None: 255}
_special_day_inv = {255: "*", 32: "last", 33: "odd", 34: "even"}

_special_dow = {
    "*": 255,
    "mon": 1,
    "tue": 2,
    "wed": 3,
    "thu": 4,
    "fri": 5,
    "sat": 6,
    "sun": 7,
}
_special_dow_inv = {
    255: "*",
    1: "mon",
    2: "tue",
    3: "wed",
    4: "thu",
    5: "fri",
    6: "sat",
    7: "sun",
}


def _merge(*args):
    """Create a composite pattern and compile it."""
    return re.compile(r"^" + r"[/-]".join(args) + r"(?:\s+" + _dow + ")?$")


# make a list of compiled patterns
_date_patterns = [
    _merge(_yyyy, _mm, _dd),
    _merge(_mm, _dd, _yyyy),
    _merge(_dd, _mm, _yyyy),
    _merge(_yy, _mm, _dd),
    _merge(_mm, _dd, _yy),
    _merge(_dd, _mm, _yy),
]


@bacpypes_debugging
class DatePattern(Atomic, tuple):
    """
    A date pattern is a date that may contain one or more unspecified octets
    (X'FF') or special month and day values (odd/even months, last/odd/even
    days of the month), see Clause 20.2.12.
    """

    _debug: Callable[..., None]

    @classmethod
    def cast(cls: type, arg: _Any) -> _Any:
        """Return True if arg is valid value for the class."""
        if _debug:
            DatePattern._debug("DatePattern.cast %r", arg)

        if isinstance(arg, tuple):
            if len(arg) != 4:
                raise ValueError("4-tuple expected")

            # allow a full year
            year = arg[0]
            if year >= 1900:
                if year > 2154:
                    raise ValueError("invalid year")
                arg = (year - 1900,) + arg[1:]

            # otherwise it is the year octet, 255 for the unspecified year
            elif not (0 <= year <= 255):
                raise ValueError("invalid year")

        elif isinstance(arg, datetime.date):
            # 1900 + 255 would be the unspecified year
            if not (1900 <= arg.year <= 2154):
                raise ValueError("invalid year")
            arg = (arg.year - 1900, arg.month, arg.day, arg.weekday() + 1)

        elif isinstance(arg, str):
            # lower case everything
            arg = arg.lower()

            # make a list of the contents from matching patterns
            matches = []
            for p in _date_patterns:
                m = p.match(arg)
                if m:
                    matches.append(m.groupdict())

            # try to find a good one
            match = None
            if not matches:
                raise ValueError("unmatched")

            # the "YYYY-MM-DD" form (Annex Y, the first pattern) wins, so a
            # wildcard year like "*-06-01 *" is not read as month-day-year
            iso_match = _date_patterns[0].match(arg)
            if iso_match:
                match = iso_match.groupdict()

            # if there is only one, success
            elif len(matches) == 1:
                match = matches[0]
            else:
                # check to see if they really are the same
                for a, b in zip(matches[:-1], matches[1:]):
                    if a != b:
                        raise ValueError("ambiguous")
                else:
                    match = matches[0]

            # extract the year and normalize
            year = match["year"]
            if (year == "*") or (not year):
                year = 255
            else:
                year = int(year)
                if year == 255:
                    pass
                elif year < 35:
                    year += 2000
                elif year < 100:
                    year += 1900
                elif (year < 1900) or (year > 2154):
                    # 1900 + 255 would be the unspecified year
                    raise ValueError("invalid year")

            # extract the month and normalize
            month = match["month"]
            if month in _special_mon:
                month = _special_mon[month]
            else:
                month = int(month)
                if month == 255:
                    pass
                elif (month == 0) or (month > 14):
                    raise ValueError("invalid month")

            # extract the day and normalize
            day = match["day"]
            if day in _special_day:
                day = _special_day[day]
            else:
                day = int(day)
                if day == 255:
                    pass
                elif (day == 0) or (day > 34):
                    raise ValueError("invalid day")

            # extract the day-of-week and normalize
            day_of_week = match["dow"]
            if day_of_week in _special_dow:
                day_of_week = _special_dow[day_of_week]
            elif not day_of_week:
                pass
            else:
                day_of_week = int(day_of_week)
                if day_of_week == 255:
                    pass
                elif (day_of_week == 0) or (day_of_week > 7):
                    raise ValueError("invalid day of week")

            # year becomes the correct octet
            if year != 255:
                year -= 1900

            # check for special values
            if year == 255:
                if not day_of_week:
                    day_of_week = 255
            elif month in _special_mon_inv:
                if not day_of_week:
                    day_of_week = 255
            elif day in _special_day_inv:
                if not day_of_week:
                    day_of_week = 255
            elif not day_of_week:
                try:
                    day_of_week = (
                        datetime.datetime(year + 1900, month, day).weekday() + 1
                    )
                except OverflowError:
                    pass

            # save the value
            arg = (year, month, day, day_of_week)

        else:
            raise TypeError()

        return arg

    @classmethod
    def now(cls: type, when: Optional[float] = None) -> DatePattern:
        """Set the current value to the correct tuple based on the seconds
        since the epoch.
        """
        if when is None:
            when = time.time()
        tup = time.localtime(when)

        # convert to the correct tuple values
        value = (tup[0] - 1900, tup[1], tup[2], tup[6] + 1)

        # return an instance
        return cast(DatePattern, cls(value))

    @property
    def is_special(self) -> bool:
        """Date has wildcard values."""
        # rip it apart
        year, month, day, day_of_week = self

        return (
            (year == 255)
            or (month in _special_mon_inv)
            or (day in _special_day_inv)
            or (day_of_week == 255)
        )

    @property
    def is_unspecified(self) -> bool:
        """Date is composed entirely of unspecified octets."""
        return all(octet == 255 for octet in self)

    @property
    def date(self) -> datetime.date:
        """Return the value as a datetime.date object."""
        if self.is_special:
            raise ValueError("date contains special values")

        # rip it apart
        year, month, day, day_of_week = self

        return datetime.date(year + 1900, month, day)

    def isoformat(self) -> str:
        return self.date.isoformat()

    @classmethod
    def fromisoformat(cls: type, date_string: str) -> DatePattern:
        date_value = datetime.date.fromisoformat(date_string)

        value = (
            date_value.year - 1900,
            date_value.month,
            date_value.day,
            date_value.weekday() + 1,
        )

        # return an instance
        return cast(DatePattern, cls(value))

    def __str__(self) -> str:
        """String representation of the date."""
        # rip it apart
        year, month, day, day_of_week = self

        if year == 255:
            year = "*"
        else:
            year = str(year + 1900)

        month = _special_mon_inv.get(month, str(month))
        day = _special_day_inv.get(day, str(day))
        day_of_week = _special_dow_inv.get(day_of_week, str(day_of_week))

        return "%s-%s-%s %s" % (
            year,
            month,
            day,
            day_of_week,
        )

    def encode(self) -> TagList:
        """Encode an enumerated element as a tag list."""
        if _debug:
            DatePattern._debug("DatePattern.encode")

        # pack the value
        data = bytearray(self)
        if _debug:
            DatePattern._debug("    - data: %r", data)

        tag: Tag
        if self._context is None:
            tag = ApplicationTag(TagNumber.date, data)
        else:
            tag = ContextTag(self._context, data)
        if _debug:
            DatePattern._debug(f"    - tag: {tag}")

        return TagList([tag])

    @classmethod
    def decode(cls, tag_list: TagList) -> DatePattern:
        """Decode an enumerated element from a tag list."""
        if _debug:
            DatePattern._debug("DatePattern.decode %r", tag_list)

        tag: Optional[Tag] = tag_list.pop()
        if not tag:
            raise InvalidTag("date application tag expected")
        if tag.tag_class == TagClass.application:
            if cls._context is not None:
                raise InvalidTag(f"date context tag {cls._context} expected")
            if tag.tag_number != TagNumber.date:
                raise InvalidTag("date application tag expected")
        elif tag.tag_class == TagClass.context:
            if cls._context is None:
                raise InvalidTag("date application tag expected")
            if tag.tag_number != cls._context:
                raise InvalidTag("mismatched context")
        else:
            raise InvalidTag("unexpected opening/closing tag")
        if len(tag.tag_data) != 4:
            raise InvalidTag("invalid tag length")

        # get the data
        value = tuple(tag.tag_data)
        if _debug:
            DatePattern._debug("    - value: %r", value)

        # return an instance of this thing
        return cls(value)


class Date(DatePattern):
    """
    A date is a date pattern restricted to be a specific date or an
    unspecified date, see Clause 3.  The restriction is not enforced so
    values from devices that do not follow it can still be decoded, use
    is_valid to check.
    """

    @property
    def is_valid(self) -> bool:
        """Date is a specific date or an unspecified date."""
        return (not self.is_special) or self.is_unspecified


#
#   Time
#

_time_regex = re.compile(
    "^([*]|[0-9]+)[:]([*]|[0-9]+)(?:[:]([*]|[0-9]+)(?:[.]([*]|[0-9]+))?)?$"
)


@bacpypes_debugging
class TimePattern(Atomic, tuple):
    """
    A time pattern is a time that may contain one or more unspecified octets
    (X'FF'), see Clause 20.2.13.
    """

    _debug: Callable[..., None]

    @classmethod
    def cast(cls: type, arg: _Any) -> _Any:
        """Return True if arg is valid value for the class."""
        if _debug:
            TimePattern._debug("TimePattern.cast %r", arg)

        if isinstance(arg, tuple):
            if len(arg) != 4:
                raise ValueError("4-tuple expected")
        elif isinstance(arg, datetime.time):
            arg = (arg.hour, arg.minute, arg.second, int(arg.microsecond / 10000.0))
        elif isinstance(arg, str):
            tup_match = _time_regex.match(arg)
            if not tup_match:
                raise ValueError("invalid time pattern")

            tup_list = []
            tup_items = list(tup_match.groups())
            for s in tup_items[:3]:
                if s == "*":
                    tup_list.append(255)
                elif s is None:
                    if "*" in tup_items:
                        tup_list.append(255)
                    else:
                        tup_list.append(0)
                else:
                    tup_list.append(int(s))

            # fix the hundredths
            if tup_items[3] is None:
                if "*" in tup_items:
                    tup_list.append(255)
                else:
                    tup_list.append(0)
            elif tup_items[3] == "*":
                tup_list.append(255)
            else:
                tup_list.append(int((tup_items[3] + "00")[:2]))

            arg = tuple(tup_list)

        else:
            raise TypeError()

        return arg

    @classmethod
    def now(cls: type, when: Optional[float] = None) -> TimePattern:
        """
        Set the current value to the correct tuple based on the seconds
        since the epoch.
        """
        if when is None:
            when = time.time()
        tup = time.localtime(when)

        # convert to the correct tuple values
        value = (tup[3], tup[4], tup[5], int((when - int(when)) * 100))

        # return an instance
        return cast(TimePattern, cls(value))

    @property
    def is_special(self) -> bool:
        """Time has wildcard values."""
        # rip it apart
        hour, minute, second, hundredth = self

        return (hour == 255) or (minute == 255) or (second == 255) or (hundredth == 255)

    @property
    def is_unspecified(self) -> bool:
        """Time is composed entirely of unspecified octets."""
        return all(octet == 255 for octet in self)

    @property
    def time(self) -> datetime.time:
        """Return the value as a datetime.time object."""
        if self.is_special:
            raise ValueError("time contains special values")
        # rip it apart
        hour, minute, second, hundredth = self

        return datetime.time(hour, minute, second, hundredth * 10000)

    def isoformat(self) -> str:
        return self.time.isoformat()

    @classmethod
    def fromisoformat(cls: type, time_string: str) -> TimePattern:
        time_value = datetime.time.fromisoformat(time_string)

        value = (
            time_value.hour,
            time_value.minute,
            time_value.second,
            time_value.microsecond // 10000,
        )

        # return an instance
        return cast(TimePattern, cls(value))

    def __str__(self) -> str:
        # rip it apart
        hour, minute, second, hundredth = self

        rslt = ""
        if hour == 255:
            rslt += "*:"
        else:
            rslt += "%02d:" % (hour,)
        if minute == 255:
            rslt += "*:"
        else:
            rslt += "%02d:" % (minute,)
        if second == 255:
            rslt += "*."
        else:
            rslt += "%02d." % (second,)
        if hundredth == 255:
            rslt += "*"
        else:
            rslt += "%02d" % (hundredth,)

        return rslt

    def encode(self) -> TagList:
        """Encode an enumerated element as a tag list."""
        if _debug:
            TimePattern._debug("TimePattern.encode")

        # pack the value
        data = bytearray(self)
        if _debug:
            TimePattern._debug("    - data: %r", data)

        tag: Tag
        if self._context is None:
            tag = ApplicationTag(TagNumber.time, data)
        else:
            tag = ContextTag(self._context, data)
        if _debug:
            TimePattern._debug(f"    - tag: {tag}")

        return TagList([tag])

    @classmethod
    def decode(cls, tag_list: TagList) -> TimePattern:
        """Decode an enumerated element from a tag list."""
        if _debug:
            TimePattern._debug("TimePattern.decode %r", tag_list)

        tag: Optional[Tag] = tag_list.pop()
        if not tag:
            raise InvalidTag("time application tag expected")
        if tag.tag_class == TagClass.application:
            if cls._context is not None:
                raise InvalidTag(f"enumerated context tag {cls._context} expected")
            if tag.tag_number != TagNumber.time:
                raise InvalidTag("time application tag expected")
        elif tag.tag_class == TagClass.context:
            if cls._context is None:
                raise InvalidTag("time application tag expected")
            if tag.tag_number != cls._context:
                raise InvalidTag("mismatched context")
        else:
            raise InvalidTag("unexpected opening/closing tag")
        if len(tag.tag_data) != 4:
            raise InvalidTag("invalid tag length")

        # get the data
        value = tuple(tag.tag_data)
        if _debug:
            TimePattern._debug("    - value: %r", value)

        # return an instance of this thing
        return cls(value)


class Time(TimePattern):
    """
    A time is a time pattern restricted to be a specific time or an
    unspecified time, see Clause 3.  The restriction is not enforced so
    values from devices that do not follow it can still be decoded, use
    is_valid to check.
    """

    @property
    def is_valid(self) -> bool:
        """Time is a specific time or an unspecified time."""
        return (not self.is_special) or self.is_unspecified


class ObjectType(Enumerated):
    _vendor_range = (128, 1023)
    _high_limit: int = 1023
    accessCredential = 32
    accessDoor = 30
    accessPoint = 33
    accessRights = 34
    accessUser = 35
    accessZone = 36
    accumulator = 23
    alertEnrollment = 52
    analogInput = 0
    analogOutput = 1
    analogValue = 2
    auditLog = 61
    auditReporter = 62
    averaging = 18
    binaryInput = 3
    binaryLightingOutput = 55
    binaryOutput = 4
    binaryValue = 5
    bitstringValue = 39
    calendar = 6
    channel = 53
    characterstringValue = 40
    color = 63
    colorTemperature = 64
    command = 7
    credentialDataInput = 37
    datepatternValue = 41
    dateValue = 42
    datetimepatternValue = 43
    datetimeValue = 44
    device = 8
    directory = 65
    elevatorGroup = 57
    escalator = 58
    eventEnrollment = 9
    eventLog = 25
    file = 10
    globalGroup = 26
    group = 11
    integerValue = 45
    largeAnalogValue = 46
    lifeSafetyPoint = 21
    lifeSafetyZone = 22
    lift = 59
    lightingOutput = 54
    loadControl = 28
    loop = 12
    multiStateInput = 13
    multiStateOutput = 14
    multiStateValue = 19
    networkSecurity = 38
    networkPort = 56
    notificationClass = 15
    notificationForwarder = 51
    octetstringValue = 47
    positiveIntegerValue = 48
    program = 16
    pulseConverter = 24
    schedule = 17
    staging = 60
    structuredView = 29
    timepatternValue = 49
    timeValue = 50
    timer = 31
    trendLog = 20
    trendLogMultiple = 27


class PropertyIdentifier(Enumerated):
    _vendor_range = (512, 4194303)
    _asn1_overrides = {4194349: "max-proxied-i-ams-per-second"}
    absenteeLimit = 244
    acceptedModes = 175
    accessAlarmEvents = 245
    accessDoors = 246
    accessEvent = 247
    accessEventAuthenticationFactor = 248
    accessEventCredential = 249
    accessEventTag = 322
    accessEventTime = 250
    accessTransactionEvents = 251
    accompaniment = 252
    accompanimentTime = 253
    ackedTransitions = 0
    ackRequired = 1
    action = 2
    actionText = 3
    activationTime = 254
    activeAuthenticationPolicy = 255
    activeCovMultipleSubscriptions = 481
    activeCovSubscriptions = 152
    activeText = 4
    activeVtSessions = 5
    actualShedLevel = 212
    additionalReferencePorts = 508
    adjustValue = 176
    alarmValue = 6
    alarmValues = 7
    alignIntervals = 193
    all = 8
    allowGroupDelayInhibit = 365
    allWritesSuccessful = 9
    apduLength = 399
    apduSegmentTimeout = 10
    apduTimeout = 11
    applicationSoftwareVersion = 12
    archive = 13
    assignedAccessRights = 256
    assignedLandingCalls = 447
    attemptedSamples = 124
    auditableOperations = 501
    auditLevel = 498
    auditNotificationRecipient = 499
    auditPriorityFilter = 500
    auditSourceReporter = 497
    authenticationFactors = 257
    authenticationPolicyList = 258
    authenticationPolicyNames = 259
    authenticationStatus = 260
    authorizationCache = 4194343
    authorizationExemptions = 364
    authorizationGroups = 4194344
    authorizationMode = 261
    authorizationPolicy = 4194345
    authorizationScopes = 4194346
    authorizationServer = 4194347
    authorizationStatus = 4194348
    autoSubordinateDiscovery = 169
    averageValue = 125
    backupAndRestoreState = 338
    backupFailureTimeout = 153
    backupPreparationTime = 339
    bacnetIPGlobalAddress = 407
    bacnetIPMode = 408
    bacnetIPMulticastAddress = 409
    bacnetIPNATTraversal = 410
    bacnetIPUDPPort = 412
    bacnetIPv6Mode = 435
    bacnetIPv6MulticastAddress = 440
    bacnetIPv6UDPPort = 438
    baseDeviceSecurityPolicy = 327
    bbmdAcceptFDRegistrations = 413
    bbmdBroadcastDistributionTable = 414
    bbmdForeignDeviceTable = 415
    belongsTo = 262
    bias = 14
    bitMask = 342
    bitText = 343
    blinkWarnEnable = 373
    bufferSize = 126
    carAssignedDirection = 448
    carDoorCommand = 449
    carDoorStatus = 450
    carDoorText = 451
    carDoorZone = 452
    carDriveStatus = 453
    carLoad = 454
    carLoadUnits = 455
    carMode = 456
    carMovingDirection = 457
    carPosition = 458
    certificateSigningRequestFile = 509
    changeOfStateCount = 15
    changeOfStateTime = 16
    changesPending = 416
    channelNumber = 366
    clientCovIncrement = 127
    colorCommand = 4194334
    colorOverride = 4194328
    colorReference = 4194329
    command = 417
    commandTimeArray = 430
    commandValidationResult = 510
    configurationFiles = 154
    controlGroups = 367
    controlledVariableReference = 19
    controlledVariableUnits = 20
    controlledVariableValue = 21
    count = 177
    countBeforeChange = 178
    countChangeTime = 179
    covIncrement = 22
    covPeriod = 180
    covResubscriptionInterval = 128
    covuPeriod = 349
    covuRecipients = 350
    credentialDisable = 263
    credentials = 265
    credentialsInZone = 266
    credentialStatus = 264
    currentCommandPriority = 431
    currentHealth = 4194307
    databaseRevision = 155
    dateList = 23
    daylightSavingsStatus = 24
    daysRemaining = 267
    deadband = 25
    defaultColor = 4194330
    defaultColorTemperature = 4194331
    defaultFadeTime = 374
    defaultOnValue = 4194341
    defaultPresentValue = 492
    defaultRampRate = 375
    defaultStepIncrement = 376
    defaultSubordinateRelationship = 490
    defaultTimeout = 393
    deleteOnForward = 502
    deployedProfileLocation = 484
    derivativeConstant = 26
    derivativeConstantUnits = 27
    description = 28
    descriptionOfHalt = 29
    deviceAddressBinding = 30
    deviceAddressProxyEnable = 4194338
    deviceAddressProxyTable = 4194339
    deviceAddressProxyTimeout = 4194340
    deviceType = 31
    deviceUUID = 507
    directoryRevision = 4194351
    directReading = 156
    discoveryStatus = 4194350
    distributionKeyRevision = 328
    doNotHide = 329
    doorAlarmState = 226
    doorExtendedPulseTime = 227
    doorMembers = 228
    doorOpenTooLongTime = 229
    doorPulseTime = 230
    doorStatus = 231
    doorUnlockDelayTime = 232
    dutyWindow = 213
    effectivePeriod = 32
    egressActive = 386
    egressTime = 377
    elapsedActiveTime = 33
    elevatorGroup = 459
    enable = 133
    energyMeter = 460
    energyMeterRef = 461
    entryPoints = 268
    errorLimit = 34
    escalatorMode = 462
    eventAlgorithmInhibit = 354
    eventAlgorithmInhibitRef = 355
    eventDetectionEnable = 353
    eventEnable = 35
    eventMessageTexts = 351
    eventMessageTextsConfig = 352
    eventParameters = 83
    eventState = 36
    eventTimeStamps = 130
    eventType = 37
    exceptionSchedule = 38
    executionDelay = 368
    exitPoints = 269
    expectedShedLevel = 214
    expirationTime = 270
    extendedTimeEnable = 271
    failedAttemptEvents = 272
    failedAttempts = 273
    failedAttemptsTime = 274
    faultHighLimit = 388
    faultLowLimit = 389
    faultParameters = 358
    faultSignals = 463
    faultType = 359
    faultValues = 39
    fdBBMDAddress = 418
    fdSubscriptionLifetime = 419
    feedbackValue = 40
    fileAccessMethod = 41
    fileSize = 42
    fileType = 43
    firmwareRevision = 44
    floorNumber = 506
    floorText = 464
    fullDutyBaseline = 215
    globalIdentifier = 323
    groupID = 465
    groupMemberNames = 346
    groupMembers = 345
    groupMode = 467
    highEndTrim = 4194335
    higherDeck = 468
    highLimit = 45
    inactiveText = 46
    initialTimeout = 394
    inProcess = 47
    inProgress = 378
    inputReference = 181
    installationID = 469
    instanceOf = 48
    instantaneousPower = 379
    integralConstant = 49
    integralConstantUnits = 50
    interfaceValue = 387
    intervalOffset = 195
    ipAddress = 400
    ipDefaultGateway = 401
    ipDHCPEnable = 402
    ipDHCPLeaseTime = 403
    ipDHCPLeaseTimeRemaining = 404
    ipDHCPServer = 405
    ipDNSServer = 406
    ipSubnetMask = 411
    ipv6Address = 436
    ipv6AutoAddressingEnable = 442
    ipv6DefaultGateway = 439
    ipv6DHCPLeaseTime = 443
    ipv6DHCPLeaseTimeRemaining = 444
    ipv6DHCPServer = 445
    ipv6DNSServer = 441
    ipv6PrefixLength = 437
    ipv6ZoneIndex = 446
    issueConfirmedNotifications = 51
    issuerCertificateFiles = 511
    isUTC = 344
    keySets = 330
    landingCallControl = 471
    landingCalls = 470
    landingDoorStatus = 472
    lastAccessEvent = 275
    lastAccessPoint = 276
    lastCommandTime = 432
    lastCredentialAdded = 277
    lastCredentialAddedTime = 278
    lastCredentialRemoved = 279
    lastCredentialRemovedTime = 280
    lastKeyServer = 331
    lastNotifyRecord = 173
    lastOnValue = 4194342
    lastPriority = 369
    lastRestartReason = 196
    lastRestoreTime = 157
    lastStateChange = 395
    lastUseTime = 281
    lifeSafetyAlarmValues = 166
    lightingCommand = 380
    lightingCommandDefaultPriority = 381
    limitEnable = 52
    limitMonitoringInterval = 182
    linkSpeed = 420
    linkSpeedAutonegotiate = 422
    linkSpeeds = 421
    listOfGroupMembers = 53
    listOfObjectPropertyReferences = 54
    listOfSessionKeys = 55
    localDate = 56
    localForwardingOnly = 360
    localTime = 57
    location = 58
    lockout = 282
    lockoutRelinquishTime = 283
    lockStatus = 233
    logBuffer = 131
    logDeviceObjectProperty = 132
    loggingObject = 183
    loggingRecord = 184
    loggingType = 197
    logInterval = 134
    lowDiffLimit = 390
    lowEndTrim = 4194336
    lowerDeck = 473
    lowLimit = 59
    macAddress = 423
    machineRoomID = 474
    maintenanceRequired = 158
    makingCarCall = 475
    manipulatedVariableReference = 60
    manualSubordinateAddressBinding = 170
    maskedAlarmValues = 234
    masterExemption = 284
    maxActualValue = 382
    maxApduLengthAccepted = 62
    maxBvlcLengthAccepted = 4194304
    maxFailedAttempts = 285
    maximumOutput = 61
    maximumSendDelay = 503
    maximumValue = 135
    maximumValueTimestamp = 149
    maxInfoFrames = 63
    maxManager = 64
    maxNpduLengthAccepted = 4194305
    maxPresValue = 65
    maxProxiedIAmsPerSecond = 4194349
    maxSegmentsAccepted = 167
    memberOf = 159
    members = 286
    memberStatusFlags = 347
    minActualValue = 383
    minimumOffTime = 66
    minimumOnTime = 67
    minimumOutput = 68
    minimumValue = 136
    minimumValueTimestamp = 150
    minPresValue = 69
    mode = 160
    modelName = 70
    modificationDate = 71
    monitoredObjects = 504
    musterPoint = 287
    negativeAccessRules = 288
    networkAccessSecurityPolicies = 332
    networkInterfaceName = 424
    networkNumber = 425
    networkNumberQuality = 426
    networkType = 427
    nextStoppingFloor = 476
    nodeSubtype = 207
    nodeType = 208
    notificationClass = 17
    notificationThreshold = 137
    notifyType = 72
    numberOfApduRetries = 73
    numberOfAuthenticationPolicies = 289
    numberOfStates = 74
    objectIdentifier = 75
    objectList = 76
    objectName = 77
    objectPropertyReference = 78
    objectType = 79
    occupancyCount = 290
    occupancyCountAdjust = 291
    occupancyCountEnable = 292
    occupancyExemption = 293
    occupancyLowerLimit = 294
    occupancyLowerLimitEnforced = 295
    occupancyState = 296
    occupancyUpperLimit = 297
    occupancyUpperLimitEnforced = 298
    operationalCertificateFile = 4194306
    operationDirection = 477
    operationExpected = 161
    optional = 80
    outOfService = 81
    outputUnits = 82
    overrideColorReference = 4194332
    packetReorderTime = 333
    passbackExemption = 299
    passbackMode = 300
    passbackTimeout = 301
    passengerAlarm = 478
    polarity = 84
    portFilter = 363
    positiveAccessRules = 302
    power = 384
    powerMode = 479
    prescale = 185
    presentStage = 493
    presentValue = 85
    priority = 86
    priorityArray = 87
    priorityForWriting = 88
    processIdentifier = 89
    processIdentifierFilter = 361
    profileLocation = 485
    profileName = 168
    programChange = 90
    programLocation = 91
    programState = 92
    propertyList = 371
    proportionalConstant = 93
    proportionalConstantUnits = 94
    protocolLevel = 482
    protocolObjectTypesSupported = 96
    protocolRevision = 139
    protocolServicesSupported = 97
    protocolVersion = 98
    pulseRate = 186
    readOnly = 99
    reasonForDisable = 303
    reasonForHalt = 100
    recipientList = 102
    recordCount = 141
    recordsSinceNotification = 140
    referencePort = 483
    registeredCarCall = 480
    reliability = 103
    reliabilityEvaluationInhibit = 357
    relinquishDefault = 104
    represents = 491
    requestedShedLevel = 218
    requestedUpdateInterval = 348
    required = 105
    resolution = 106
    restartNotificationRecipients = 202
    restoreCompletionTime = 340
    restorePreparationTime = 341
    routingTable = 428
    scale = 187
    scaleFactor = 188
    scConnectWaitTimeout = 4194308
    scDirectConnectAcceptEnable = 4194309
    scDirectConnectAcceptUris = 4194310
    scDirectConnectBinding = 4194311
    scDirectConnectConnectionStatus = 4194312
    scDirectConnectInitiateEnable = 4194313
    scDisconnectWaitTimeout = 4194314
    scFailedConnectionRequests = 4194315
    scFailoverHubConnectionStatus = 4194316
    scFailoverHubUri = 4194317
    scHeartbeatTimeout = 4194323
    scheduleDefault = 174
    scHubConnectorState = 4194318
    scHubFunctionAcceptUris = 4194319
    scHubFunctionBinding = 4194320
    scHubFunctionConnectionStatus = 4194321
    scHubFunctionEnable = 4194322
    scMaximumReconnectTime = 4194326
    scMinimumReconnectTime = 4194327
    scPrimaryHubConnectionStatus = 4194324
    scPrimaryHubUri = 4194325
    securedStatus = 235
    securityPDUTimeout = 334
    securityTimeWindow = 335
    segmentationSupported = 107
    sendNow = 505
    serialNumber = 372
    setpoint = 108
    setpointReference = 109
    setting = 162
    shedDuration = 219
    shedLevelDescriptions = 220
    shedLevels = 221
    silenced = 163
    subordinateAddressBinding = 171
    subordinateProxyEnable = 172
    stageNames = 495
    stages = 494
    startTime = 142
    stateChangeValues = 396
    stateDescription = 222
    stateText = 110
    statusFlags = 111
    stopTime = 143
    stopWhenFull = 144
    strikeCount = 391
    structuredObjectList = 209
    subordinateAnnotations = 210
    subordinateList = 211
    subordinateNodeTypes = 487
    subordinateRelationships = 489
    subordinateTags = 488
    subscribedRecipients = 362
    supportedFormatClasses = 305
    supportedFormats = 304
    supportedSecurityAlgorithms = 336
    systemStatus = 112
    tags = 486
    targetReferences = 496
    threatAuthority = 306
    threatLevel = 307
    timeDelay = 113
    timeDelayNormal = 356
    timeOfActiveTimeReset = 114
    timeOfDeviceRestart = 203
    timeOfStateCountReset = 115
    timeOfStrikeCountReset = 392
    timerRunning = 397
    timerState = 398
    timeSynchronizationInterval = 204
    timeSynchronizationRecipients = 116
    totalRecordCount = 145
    traceFlag = 308
    trackingValue = 164
    transactionNotificationClass = 309
    transition = 385
    trigger = 205
    trimFadeTime = 4194337
    units = 117
    updateInterval = 118
    updateKeySetTimeout = 337
    updateTime = 189
    userExternalIdentifier = 310
    userInformationReference = 311
    userName = 317
    userType = 318
    usesRemaining = 319
    utcOffset = 119
    utcTimeSynchronizationRecipients = 206
    validSamples = 146
    valueBeforeChange = 190
    valueChangeTime = 192
    valueSet = 191
    valueSource = 433
    valueSourceArray = 434
    varianceValue = 151
    vendorIdentifier = 120
    vendorName = 121
    verificationTime = 326
    virtualMACAddressTable = 429
    vtClassesSupported = 122
    weeklySchedule = 123
    windowInterval = 147
    windowSamples = 148
    writeEveryScheduledAction = 4194333
    writeStatus = 370
    zoneFrom = 320
    zoneMembers = 165
    zoneTo = 321


@bacpypes_debugging
class ObjectIdentifier(Atomic, tuple):
    """
    Amazing documentation here.
    """

    _debug: Callable[..., None]
    object_type_class: type = ObjectType

    @classmethod
    def cast(cls: type, arg: _Any) -> _Any:
        """Return True if arg is valid value for the class."""
        if _debug:
            ObjectIdentifier._debug("ObjectIdentifier.cast %r", arg)

        object_type_class = getattr(cls, "object_type_class")

        if isinstance(arg, tuple):
            if len(arg) != 2:
                raise ValueError("2-tuple expected")
            obj_type, obj_instance = arg

            if not isinstance(obj_type, object_type_class):
                obj_type = object_type_class(obj_type)

            if isinstance(obj_instance, str):
                obj_instance = int(obj_instance, base=0)
            elif isinstance(obj_instance, bool) or (not isinstance(obj_instance, int)):
                raise TypeError("invalid instance type")

            if (obj_instance < 0) or (obj_instance > 4194303):
                raise ValueError("instance out of range")

            arg = (obj_type, obj_instance)

        elif isinstance(arg, int):
            if arg < 0:
                raise ValueError("unsigned integer expected")

            obj_type, obj_instance = (arg >> 22), (arg & 0x3FFFFF)
            obj_type = object_type_class(obj_type)

            arg = (obj_type, obj_instance)

        elif isinstance(arg, str):
            if "," in arg:
                arg = arg.split(",")
            elif ":" in arg:
                arg = arg.split(":")
            if len(arg) != 2:
                raise ValueError("'type,instance' or 'type:instance' expected")
            obj_type, obj_instance = arg

            obj_type = object_type_class(obj_type)
            obj_instance = int(obj_instance, base=0)
            if (obj_instance < 0) or (obj_instance > 4194303):
                raise ValueError("instance out of range")

            arg = (obj_type, obj_instance)

        else:
            raise TypeError()

        return arg

    def __int__(self) -> int:
        """Return the object identifier as a integer."""
        return cast(int, (self[0] << 22) + self[1])

    def __str__(self) -> str:
        """Return a string of the form 'type,instance'."""
        try:
            obj_type, obj_instance = self
            return str(obj_type) + "," + str(obj_instance)
        except ValueError:
            return "(uninitialized)"

    def encode(self) -> TagList:
        """Encode an enumerated element as a tag list."""
        if _debug:
            ObjectIdentifier._debug("ObjectIdentifier.encode")

        # pack the value
        data = struct.pack(">L", int(self))
        if _debug:
            Unsigned._debug("    - data: %r", data)

        tag: Tag
        if self._context is None:
            tag = ApplicationTag(TagNumber.objectIdentifier, data)
        else:
            tag = ContextTag(self._context, data)
        if _debug:
            ObjectIdentifier._debug(f"    - tag: {tag}")

        return TagList([tag])

    @classmethod
    def decode(cls, tag_list: TagList) -> ObjectIdentifier:
        """Decode an enumerated element from a tag list."""
        if _debug:
            ObjectIdentifier._debug("ObjectIdentifier.decode %r", tag_list)

        tag: Optional[Tag] = tag_list.pop()
        if not tag:
            raise InvalidTag("object identifier application tag expected")
        if tag.tag_class == TagClass.application:
            if cls._context is not None:
                raise InvalidTag(
                    f"object identifier context tag {cls._context} expected"
                )
            if tag.tag_number != TagNumber.objectIdentifier:
                raise InvalidTag("object identifier application tag expected")
        elif tag.tag_class == TagClass.context:
            if cls._context is None:
                raise InvalidTag("object identifier application tag expected")
            if tag.tag_number != cls._context:
                raise InvalidTag("mismatched context")
        else:
            raise InvalidTag("unexpected opening/closing tag")
        if len(tag.tag_data) != 4:
            raise InvalidTag("invalid tag length")

        # get the data
        value = struct.unpack(">L", tag.tag_data)[0]
        if _debug:
            ObjectIdentifier._debug("    - value: %r", value)

        # return an instance of this thing
        return cls(value)


Tag._app_tag_class = [
    Null,
    Boolean,
    Unsigned,
    Integer,
    Real,
    Double,
    OctetString,
    CharacterString,
    BitString,
    Enumerated,
    Date,
    Time,
    ObjectIdentifier,
    None,  # type: ignore[list-item]
    None,  # type: ignore[list-item]
    None,  # type: ignore[list-item]
]

# an application tagged date or time may be a pattern
Tag._app_tag_match = list(Tag._app_tag_class)
Tag._app_tag_match[TagNumber.date] = DatePattern
Tag._app_tag_match[TagNumber.time] = TimePattern
