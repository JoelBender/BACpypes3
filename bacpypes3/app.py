"""
Application Module
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import os
import re
import uuid

from functools import partial
from typing import TYPE_CHECKING
from typing import Any as _Any
from typing import Awaitable, Callable, Dict, List, Optional, Set, Tuple, Union, cast

# for computing protocol services supported
from .apdu import (
    APDU,
    AbortPDU,
    AbortReason,
    ComplexAckPDU,
    ConfirmedRequestPDU,
    ConfirmedServiceChoice,
    Error,
    ErrorPDU,
    ErrorSequence,
    IAmRequest,
    RejectPDU,
    SimpleAckPDU,
    UnconfirmedRequestPDU,
    UnconfirmedServiceChoice,
    confirmed_request_types,
    unconfirmed_request_types,
)
from .appservice import ApplicationServiceAccessPoint
from .basetypes import (
    BDTEntry,
    DateTime,
    ErrorType,
    Health,
    HostNPort,
    IPMode,
    NetworkPortCommand,
    NetworkType,
    ObjectPropertyReference,
    PropertyReference,
    ProtocolLevel,
    SCHubConnectorState,
    Segmentation,
    ServicesSupported,
)
from .comm import ApplicationServiceElement, bind
from .debugging import DebugContents, ModuleLogger, bacpypes_debugging
from .errors import AbortException, ExecutionError, RejectException, UnrecognizedService
from .ipv4.link import BBMDLinkLayer as BBMDLinkLayer_ipv4
from .ipv4.link import ForeignLinkLayer as ForeignLinkLayer_ipv4
from .ipv4.link import NormalLinkLayer as NormalLinkLayer_ipv4

# for serialized parameter initialization
from .json import json_to_element_values

# certificate File objects of a secure-connect network port
from .local.file import FileObject

# network port interpretation
from .local.networkport import NetworkPortObject

# the implementations of local objects
from .local import local_vendor_info

from .netservice import (
    NetworkServiceAccessPoint,
    NetworkServiceElement,
    RouterInfoCache,
)
from .object import DeviceObject, Object
from .object import NetworkPortObject as StandardNetworkPortObject
from .pdu import Address, SecureConnectAddress
from .primitivedata import ObjectIdentifier, ObjectType, attr_to_asn1
from .service.cov import ChangeOfValueServices
from .settings import settings

# basic services
from .service.device import (
    ReinitializeDeviceServices,
    WhoHasIHaveServices,
    WhoIsIAmServices,
)
from .service.file import FileServices
from .service.object import (
    ReadRangeServices,
    ReadWritePropertyMultipleServices,
    ReadWritePropertyServices,
)
from .vendor import get_vendor_info, VendorInfo
from .vlan.link import VirtualLinkLayer

if TYPE_CHECKING:
    # class is declared as generic in stubs but not at runtime
    APDUFuture = asyncio.Future[Optional[APDU]]
else:
    APDUFuture = asyncio.Future

# some debugging
_debug = 0
_log = ModuleLogger(globals())


# 'property[index]' matching
property_index_re = re.compile(r"^([0-9A-Za-z-_]+)(?:\[([0-9]+)\])?$")


def _local_object_class(vendor_info: VendorInfo, object_type: int) -> Optional[type]:
    """
    Return the class for a local object of this type: the one the vendor
    registered, otherwise the implementation in bacpypes3.local, otherwise
    the standard class.  The standard classes only describe objects, so a
    vendor that only registers its proprietary objects still gets a device
    object and network ports that work (#98).
    """
    return vendor_info.registered_object_classes.get(
        object_type, None
    ) or local_vendor_info.get_object_class(object_type)


def _local_variants(base_class: type):
    """
    Generate the variants of a local object class in bacpypes3.local, like
    AnalogValueObjectCmd and AnalogValueObjectIR for AnalogValueObject, and
    the properties that distinguish each one: what it requires (_required)
    beyond the base class, less the status properties it gives a value to
    when they are not provided (_defaulted).
    """
    pending = list(base_class.__subclasses__())
    seen = set()
    while pending:
        variant = pending.pop(0)
        if variant in seen:
            continue
        seen.add(variant)
        pending.extend(variant.__subclasses__())

        # subclasses written by applications are not variants
        if not variant.__module__.startswith("bacpypes3.local."):
            continue

        required: Set[str] = set()
        defaulted: Set[str] = set()
        for cls in variant.__mro__:
            if cls in base_class.__mro__:
                continue
            required.update(cls.__dict__.get("_required", ()))
            defaulted.update(cls.__dict__.get("_defaulted", ()))
        distinguishing = required - defaulted
        if distinguishing:
            yield variant, distinguishing


def _select_local_object_class(
    vendor_info: VendorInfo,
    object_type: int,
    has_property: Callable[[type, str], bool],
    object_identifier: str = "",
) -> Optional[type]:
    """
    Return the class for a local object of this type like _local_object_class()
    and when it is one of the implementations in bacpypes3.local, return the
    variant that matches the properties of the object, for example a
    commandable AnalogValueObjectCmd when there is a priority array.  The
    has_property(cls, attr) function says if the object has a property.

    When the properties match more than one variant and no class implements
    them all, the variant that matches the most properties is returned and a
    warning says which behavior is missing.  A class the vendor registered is
    returned as it is.
    """
    base_class = _local_object_class(vendor_info, object_type)
    if base_class is None:
        return None
    if (vendor_info is not local_vendor_info) and (
        object_type in vendor_info.registered_object_classes
    ):
        return base_class
    if not base_class.__module__.startswith("bacpypes3.local."):
        return base_class

    matches = [
        (variant, distinguishing)
        for variant, distinguishing in _local_variants(base_class)
        if all(has_property(variant, attr) for attr in distinguishing)
    ]
    if not matches:
        return base_class

    # a variant that extends another one, like AnalogValueObjectIR extends
    # AnalogValueObjectCmd, has that behavior so the other isn't missing
    candidates = [
        (variant, distinguishing)
        for variant, distinguishing in matches
        if not any(
            (other is not variant) and issubclass(other, variant)
            for other, _ in matches
        )
    ]
    candidates.sort(key=lambda match: (-len(match[1]), match[0].__name__))
    variant, distinguishing = candidates[0]
    for other, other_distinguishing in candidates[1:]:
        _log.warning(
            "%s matches %s and %s, there is no class with both, using %s"
            " so the behavior of %s (%s) is missing until there is a class"
            " that implements both",
            object_identifier or base_class.__name__,
            variant.__name__,
            other.__name__,
            variant.__name__,
            other.__name__,
            ", ".join(sorted(other_distinguishing - distinguishing)),
        )

    return variant


#
#   DeviceInfo
#


@bacpypes_debugging
@dataclasses.dataclass
class DeviceInfo(DebugContents):
    _debug_contents = (
        "device_instance",
        "device_address",
        "max_apdu_length_accepted",
        "segmentation_supported",
        "vendor_identifier",
        "max_npdu_length",
        "max_segments_accepted",
        "protocol_services_supported",
    )

    device_instance: int
    device_address: Address
    max_apdu_length_accepted: int = 1024
    segmentation_supported: Segmentation = Segmentation.noSegmentation
    vendor_identifier: Optional[int] = None
    max_segments_accepted: Optional[int] = None
    max_npdu_length: Optional[int] = None  # See Clause 19.4
    protocol_services_supported: Optional[ServicesSupported] = None


#
#   DeviceInfoCache
#


@bacpypes_debugging
class DeviceInfoCache(DebugContents):
    _debug_contents = ("address_cache++", "instance_cache++")
    _debug: Callable[..., None]

    address_cache: Dict[Address, DeviceInfo]
    instance_cache: Dict[int, DeviceInfo]

    def __init__(self, device_info_class=DeviceInfo):
        if _debug:
            DeviceInfoCache._debug("__init__")

        # a little error checking
        if not issubclass(device_info_class, DeviceInfo):
            raise ValueError("not a DeviceInfo subclass: %r" % (device_info_class,))

        # empty caches
        self.address_cache = {}
        self.instance_cache = {}

        # class for new records
        self.device_info_class = device_info_class

    async def get_device_info(self, addr: Union[Address, int]) -> Optional[DeviceInfo]:
        if _debug:
            DeviceInfoCache._debug("get_device_info %r", addr)

        # get the info if it's there
        if isinstance(addr, Address):
            device_info = self.address_cache.get(addr, None)
        elif isinstance(addr, int):
            device_info = self.instance_cache.get(addr, None)
        else:
            raise TypeError("address or device instance")
        if _debug:
            DeviceInfoCache._debug("    - device_info: %r", device_info)

        return device_info

    async def set_device_info(self, apdu: IAmRequest):
        """
        Create/update a device information record based on the contents of an
        IAmRequest and put it in the cache.
        """
        if _debug:
            DeviceInfoCache._debug("set_device_info %r", apdu)

        # make sure the apdu is an I-Am
        if not isinstance(apdu, IAmRequest):
            raise ValueError("not an IAmRequest: %r" % (apdu,))

        # get the primary keys
        device_address = apdu.pduSource
        device_instance = apdu.iAmDeviceIdentifier[1]

        # check for existing references
        info1 = self.address_cache.get(device_address, None)
        info2 = self.instance_cache.get(device_instance, None)

        device_info = None
        if info1 and info2 and (info1 is info2):
            device_info = info1
            if _debug:
                DeviceInfoCache._debug("    - update: %r", device_info)

        elif info1 or info2:
            log_message = f"I-Am from {device_address}, device {device_instance}:"
            if info1:
                log_message += f" was device {info1.device_instance}"
                del self.instance_cache[info1.device_instance]
            if info2:
                log_message += f" was address {info2.device_address}"
                del self.address_cache[info2.device_address]
            DeviceInfoCache._info(log_message)

        if not device_info:
            # create an entry
            device_info = self.device_info_class(device_instance, device_address)
            device_info.deviceIdentifier = device_instance
            device_info.address = device_address

            # put it in the cache, replacing possible existing instance(s)
            self.address_cache[device_address] = device_info
            self.instance_cache[device_instance] = device_info

        # update record contents
        device_info.max_apdu_length_accepted = apdu.maxAPDULengthAccepted
        device_info.segmentation_supported = apdu.segmentationSupported
        device_info.vendor_identifier = apdu.vendorID

        return device_info

    async def update_device_info(self, device_info: DeviceInfo) -> None:
        """
        Update a device information record based on what was changed
        from the APCI information from the segmentation state
        machine.

        Subclasses that store device information somewhere other than the
        address and instance cache dictionaries (see the custom-device-cache.py
        sample) should override this along with get_device_info() and
        set_device_info().
        """
        if _debug:
            DeviceInfoCache._debug("update_device_info %r", device_info)

        # get the primary keys
        device_address = device_info.device_address
        device_instance = device_info.device_instance

        # check for existing references
        info1 = self.address_cache.get(device_address, None)
        info2 = self.instance_cache.get(device_instance, None)

        # if any of these references are different the cache has been
        # updated while a segmentation state machine was running, just
        # log it, unless it was not populated
        if (info1 is not None or info2 is not None) and (
            (device_info is not info1) or (device_info is not info2)
        ):
            DeviceInfoCache._info(f"Cache update for device {device_instance}")

        # put it in the cache, replacing possible existing instance(s)
        self.address_cache[device_address] = device_info
        self.instance_cache[device_instance] = device_info

    def acquire(self, device_info: DeviceInfo) -> None:
        """
        This function is called by the segmentation state machine when it
        will be using the device information.
        """
        if _debug:
            DeviceInfoCache._debug("acquire %r", device_info)

        # reference bump
        device_info._ref_count += 1

    def release(self, device_info: DeviceInfo) -> None:
        """
        This function is called by the segmentation state machine when it
        has finished with the device information.
        """
        if _debug:
            DeviceInfoCache._debug("release %r", device_info)

        # this information record might be used by more than one SSM
        if device_info._ref_count == 0:
            raise RuntimeError("reference count")

        # decrement the reference count
        device_info._ref_count -= 1


#
#   Application
#


@bacpypes_debugging
class Application(
    ApplicationServiceElement,
    WhoIsIAmServices,
    WhoHasIHaveServices,
    ReadWritePropertyServices,
    ReadWritePropertyMultipleServices,
    ReadRangeServices,
    ChangeOfValueServices,
    FileServices,
    ReinitializeDeviceServices,
):
    _debug: Callable[..., None]
    _warning: Callable[..., None]
    _exception: Callable[..., None]
    _startup_disabled = False

    asap: ApplicationServiceAccessPoint
    nsap: NetworkServiceAccessPoint
    nse: NetworkServiceElement

    device_object: Optional[DeviceObject] = None
    device_info_cache: DeviceInfoCache

    objectName: Dict[str, _Any]
    objectIdentifier: Dict[ObjectIdentifier, _Any]
    link_layers: Dict[ObjectIdentifier, _Any]
    _closing_tasks: Set[asyncio.Task]
    _startup_task: Optional[asyncio.Task]

    next_invoke_id: int
    _requests: Dict[Address, List[Tuple[APDU, APDUFuture]]]
    _request_tasks: Set[asyncio.Task]

    def __init__(
        self, *args, device_info_cache: Optional[DeviceInfoCache] = None, **kwargs
    ):
        if _debug:
            Application._debug(
                "__init__ device_info_cache=%r %r",
                device_info_cache,
                kwargs,
            )

        # local objects by ID and name
        self.objectName = {}
        self.objectIdentifier = {}

        # references to link layer objects, and the tasks of link layers that
        # are closing asynchronously
        self.link_layers = {}
        self._closing_tasks = set()

        # the task that waits for the link layers before starting up
        self._startup_task = None

        # objects added before the event loop was running, their _post_init()
        # is started by ready(), startup() or an add_object() in the loop
        self._deferred_post_init: List[_Any] = []

        # use the provided cache or make a default one
        self.device_info_cache = device_info_cache or DeviceInfoCache()

        self.next_invoke_id = 0
        self._requests = {}

        # the tasks that are sending confirmed requests
        self._request_tasks = set()

        # set by close(), nothing more is sent
        self._closed = False

        # other services
        ChangeOfValueServices.__init__(self)

    @classmethod
    def from_object_list(
        cls,
        objects: List[Object],
        device_info_cache: Optional[DeviceInfoCache] = None,
        router_info_cache: Optional[RouterInfoCache] = None,
        aseID=None,
    ) -> Application:
        """
        Create an instance of an Application given a list of objects.
        """
        if _debug:
            Application._debug(
                "from_object_list %s device_info_cache=%r aseID=%r",
                repr(objects),
                device_info_cache,
                aseID,
            )

        # find the device object
        device_object = None
        for obj in objects:
            if not isinstance(obj, DeviceObject):
                continue
            if device_object is not None:
                raise RuntimeError("duplicate device object")
            device_object = obj
        if device_object is None:
            raise RuntimeError("missing device object")

        # create a base instance
        app = cls(device_info_cache=device_info_cache, aseID=aseID)

        # a application service access point will be needed
        app.asap = ApplicationServiceAccessPoint(device_object, app.device_info_cache)

        # a network service access point will be needed
        app.nsap = NetworkServiceAccessPoint(router_info_cache=router_info_cache)

        # give the NSAP a generic network layer service element
        app.nse = NetworkServiceElement()
        bind(app.nse, app.nsap)

        # bind the top layers
        bind(app, app.asap, app.nsap)

        # add the objects, the device object first and network ports last, so
        # the objects a network port refers to, like File objects with the
        # BACnet/SC credentials, are already there
        try:
            for obj in sorted(
                objects,
                key=lambda obj: (
                    0
                    if isinstance(obj, DeviceObject)
                    else (2 if isinstance(obj, NetworkPortObject) else 1)
                ),
            ):
                app.add_object(obj)
        except Exception:
            # the caller doesn't get the application, so stop what the objects
            # that were added started and close the link layers of the network
            # ports, objects that were not added have not started anything
            app.close()
            for obj in objects:
                obj._app = None
            raise

        # once the link layers are ready, start up
        app._schedule_startup()

        # return the built application
        return app

    @classmethod
    def from_json(
        cls,
        objects: List[Dict[str, _Any]],
        device_info_cache: Optional[DeviceInfoCache] = None,
        router_info_cache: Optional[RouterInfoCache] = None,
        aseID=None,
    ) -> Application:
        """
        Create an instance of an Application after converting the objects
        from JSON objects to BACpypes objects.
        """
        if _debug:
            Application._debug(
                "from_json %s device_info_cache=%r aseID=%r",
                repr(objects),
                device_info_cache,
                aseID,
            )

        # first pass, look for the device object and the vendor identifier
        # to get the context to instantiate objects, continue scanning the
        # list to make sure there isn't more than one device object
        vendor_identifier = None
        for obj in objects:
            object_identifier = obj.get("object-identifier", None)
            if not object_identifier:
                raise RuntimeError("missing object identifier")
            if _debug:
                Application._debug("    - object_identifier: %r", object_identifier)

            # the object types are checked in the second pass when the vendor
            # is known, a proprietary object type isn't a device object
            try:
                object_type = ObjectType(object_identifier.split(",")[0])
            except ValueError:
                continue
            if _debug:
                Application._debug("    - object_type: %r", object_type)

            if object_type != ObjectType.device:
                continue
            if vendor_identifier is not None:
                raise RuntimeError("multiple device objects")

            vendor_identifier = obj.get("vendor-identifier", None)
            if vendor_identifier is None:
                raise RuntimeError("missing vendor identifier")

        # should be found at this point
        if vendor_identifier is None:
            raise RuntimeError("missing vendor identifier")
        if _debug:
            Application._debug("    - vendor_identifier: %r", vendor_identifier)
        vendor_info = get_vendor_info(vendor_identifier)
        if _debug:
            Application._debug("    - vendor_info: %r", vendor_info)

        # convert the object as JSON to objects
        object_list: List[Object] = []
        for obj in objects:
            object_identifier = obj.get("object-identifier", None)
            if not object_identifier:
                raise RuntimeError("missing object identifier")

            # the object type in the identifier and the object type property,
            # if there is one, can each be a name or a number (#98)
            implicit_type = object_identifier.split(",")[0]
            explicit_type = obj.get("object-type", None)
            try:
                object_type = vendor_info.object_type(implicit_type)
            except ValueError:
                raise RuntimeError(f"unknown object type: {implicit_type!r}")
            if explicit_type not in (None, ""):
                try:
                    explicit_object_type = vendor_info.object_type(explicit_type)
                except ValueError:
                    raise RuntimeError(f"unknown object type: {explicit_type!r}")
                if int(explicit_object_type) != int(object_type):
                    raise RuntimeError(
                        f"mismatched object type: {explicit_type!r}"
                        f" and {object_identifier!r}"
                    )
            if _debug:
                Application._debug("    - object_type: %r", object_type)

            # using vendor info get the appropriate class for this type, the
            # properties of the object pick the local variant
            def has_property(cls: type, attr: str, obj=obj) -> bool:
                name = cls._element_names.get(attr) or attr_to_asn1(attr)
                return obj.get(name, None) is not None

            object_class = _select_local_object_class(
                vendor_info, object_type, has_property, object_identifier
            )
            if _debug:
                Application._debug("    - object_class: %r", object_class)
            if not object_class:
                raise RuntimeError(f"unsupported object type: {object_type}")

            # the conversion takes the properties it knows, what is left over
            # can be used by the object, e.g., the data of a File object, and
            # the values are given to the class because some objects need
            # values when they are created, like a local Schedule object
            extra = dict(obj)
            values = json_to_element_values(extra, object_class)
            new_object = cast(Object, object_class(**values))
            if _debug:
                Application._debug("    - new_object: %r", new_object)
            if extra and hasattr(new_object, "from_json_extra"):
                new_object.from_json_extra(extra)

            object_list.append(new_object)

        # continue the build process
        return cls.from_object_list(
            object_list,
            device_info_cache=device_info_cache,
            router_info_cache=router_info_cache,
            aseID=aseID,
        )

    @classmethod
    def from_rdflib(
        cls,
        graph: _Any,
        device_iri: _Any,
        device_info_cache: Optional[DeviceInfoCache] = None,
        router_info_cache: Optional[RouterInfoCache] = None,
        aseID=None,
    ) -> Application:
        """
        Create an instance of an Application from the objects in an rdflib
        graph.  The device IRI is a bacnet:Device node and the objects are
        the nodes it bacnet:contains (Addendum 135-2024ct YY.4), one of
        which is the Device Object with the vendor identifier.  The graph
        may also be a BACnetGraph.  There is no RDF form of the contents of
        a File Object, so they are created without data.
        """
        if _debug:
            Application._debug(
                "from_rdflib %r %r device_info_cache=%r aseID=%r",
                graph,
                device_iri,
                device_info_cache,
                aseID,
            )

        # imported here so 'rdflib' remains an optional dependency
        try:
            from rdflib import Literal, URIRef
            from .rdf.core import BACnetGraph
            from .rdf.util import (
                BACNET,
                _member_name,
                element_predicate,
                graph_to_element_values,
                unsigned_decode,
            )
        except ImportError:
            raise RuntimeError("rdflib required")

        if isinstance(graph, BACnetGraph):
            graph = graph.graph

        members = list(graph.objects(device_iri, BACNET.contains))
        if not members:
            raise RuntimeError(f"no objects: {device_iri}")

        # first pass, find the object identifier of each object and the
        # device object with the vendor identifier, there must be only one
        member_identifiers = []
        vendor_identifier = None
        for member in members:
            object_identifier = graph.value(member, BACNET["object-identifier"])
            if not isinstance(object_identifier, Literal) or not str(object_identifier):
                raise RuntimeError(f"missing object identifier: {member}")
            object_identifier = str(object_identifier)
            if _debug:
                Application._debug("    - object_identifier: %r", object_identifier)
            member_identifiers.append((member, object_identifier))

            # the object types are checked in the second pass when the vendor
            # is known, a proprietary object type isn't a device object
            try:
                object_type = ObjectType(object_identifier.split(",")[0])
            except ValueError:
                continue
            if object_type != ObjectType.device:
                continue
            if vendor_identifier is not None:
                raise RuntimeError("multiple device objects")

            vendor_identifier_node = graph.value(member, BACNET["vendor-identifier"])
            if vendor_identifier_node is None:
                raise RuntimeError("missing vendor identifier")
            try:
                vendor_identifier = int(unsigned_decode(graph, vendor_identifier_node))
            except (AssertionError, ValueError):
                raise RuntimeError(
                    f"invalid vendor identifier: {vendor_identifier_node!r}"
                )

        # should be found at this point
        if vendor_identifier is None:
            raise RuntimeError("missing device object")
        if _debug:
            Application._debug("    - vendor_identifier: %r", vendor_identifier)
        vendor_info = get_vendor_info(vendor_identifier)
        if _debug:
            Application._debug("    - vendor_info: %r", vendor_info)

        # convert the objects in the graph to objects
        object_list: List[Object] = []
        for member, object_identifier in member_identifiers:
            # the object type in the identifier and the object type property,
            # if there is one, can each be a name or a number (#98)
            implicit_type = object_identifier.split(",")[0]
            try:
                object_type = vendor_info.object_type(implicit_type)
            except ValueError:
                raise RuntimeError(f"unknown object type: {implicit_type!r}")

            explicit_type_node = graph.value(member, BACNET["object-type"])
            if explicit_type_node is not None:
                # bacnet:ObjectType.analog-input, or a literal name or number
                explicit_type: _Any
                if isinstance(explicit_type_node, URIRef):
                    try:
                        explicit_type = _member_name(explicit_type_node, ObjectType)
                    except ValueError:
                        raise RuntimeError(
                            f"unknown object type: {str(explicit_type_node)!r}"
                        )
                elif isinstance(explicit_type_node.value, int):
                    explicit_type = explicit_type_node.value
                else:
                    explicit_type = str(explicit_type_node)
                try:
                    explicit_object_type = vendor_info.object_type(explicit_type)
                except ValueError:
                    raise RuntimeError(f"unknown object type: {explicit_type!r}")
                if int(explicit_object_type) != int(object_type):
                    raise RuntimeError(
                        f"mismatched object type: {explicit_type!r}"
                        f" and {object_identifier!r}"
                    )
            if _debug:
                Application._debug("    - object_type: %r", object_type)

            # using vendor info get the appropriate class for this type
            # the predicates of the object pick the local variant
            predicates = set(graph.predicates(member, None))

            def has_property(cls: type, attr: str, predicates=predicates) -> bool:
                return element_predicate(cls, attr) in predicates

            object_class = _select_local_object_class(
                vendor_info, object_type, has_property, object_identifier
            )
            if _debug:
                Application._debug("    - object_class: %r", object_class)
            if not object_class:
                raise RuntimeError(f"unsupported object type: {object_type}")

            # decode the property values first and give them to the class,
            # some objects need values when they are created
            try:
                values = graph_to_element_values(graph, member, object_class)
                new_object = cast(Object, object_class(**values))
            except Exception as err:
                raise RuntimeError(f"{member}: {err}") from err
            if _debug:
                Application._debug("    - new_object: %r", new_object)

            object_list.append(new_object)

        # continue the build process
        return cls.from_object_list(
            object_list,
            device_info_cache=device_info_cache,
            router_info_cache=router_info_cache,
            aseID=aseID,
        )

    @classmethod
    def from_args(
        cls,
        args: argparse.Namespace,
        device_info_cache: Optional[DeviceInfoCache] = None,
        router_info_cache: Optional[RouterInfoCache] = None,
        aseID=None,
    ) -> Application:
        if _debug:
            Application._debug(
                "from_args %r %r device_info_cache=%r aseID=%r",
                cls,
                args,
                device_info_cache,
                aseID,
            )

        # get the vendor info for the provided identifier
        vendor_info = get_vendor_info(args.vendoridentifier)
        if vendor_info.vendor_identifier == 0:
            raise RuntimeError(f"missing vendor info: {args.vendoridentifier}")

        # get the device object class and make an instance
        device_object_class = _local_object_class(vendor_info, ObjectType.device)
        if not device_object_class:
            raise RuntimeError(
                f"vendor indentifier {args.vendoridentifier} missing device object class"
            )
        if _debug:
            Application._debug("    - device_object_class: %r", device_object_class)
        device_object = device_object_class(
            objectIdentifier=("device", int(args.instance)), objectName=args.name
        )
        if _debug:
            Application._debug("    - device_object: %r", device_object)

        # the device UUID, required for BACnet/SC
        sc_uuid = getattr(args, "sc_uuid", None)
        if sc_uuid:
            device_object.deviceUUID = uuid.UUID(sc_uuid).bytes

        # get the network port object class and make an instance
        network_port_object_class = _local_object_class(
            vendor_info, ObjectType.networkPort
        )
        if not network_port_object_class:
            raise RuntimeError(
                f"vendor indentifier {args.vendoridentifier} missing network port object class"
            )
        if _debug:
            Application._debug(
                "    - network_port_object_class: %r", network_port_object_class
            )

        sc_hub = getattr(args, "sc_hub", None)
        if sc_hub:
            # a BACnet/SC node, the VMAC should be configured
            sc_vmac = getattr(args, "sc_vmac", None)
            if sc_vmac:
                address = SecureConnectAddress(sc_vmac)
            else:
                address = SecureConnectAddress.random()
                Application._warning(
                    "generated VMAC %s, use --sc-vmac %s to keep it stable",
                    address,
                    address,
                )
            sc_kwargs = {"scPrimaryHubUri": sc_hub}
            sc_failover = getattr(args, "sc_failover", None)
            if sc_failover:
                sc_kwargs["scFailoverHubUri"] = sc_failover
        else:
            # default address is 'host' or 'host:0' for a foreign device
            address = args.address
            if not address:
                address = "host:0" if args.foreign else "host"
            sc_kwargs = {}

        # make a network port object
        network_port_object = network_port_object_class(
            address,
            objectIdentifier=("network-port", 1),
            objectName="NetworkPort-1",
            networkNumber=args.network,
            networkNumberQuality="configured" if args.network else "unknown",
            **sc_kwargs,
        )
        if _debug:
            Application._debug("    - network_port_object: %r", network_port_object)

        # maybe this is a foreign device
        if args.foreign is not None:
            network_port_object.bacnetIPMode = IPMode.foreign
            network_port_object.fdBBMDAddress = HostNPort(args.foreign)
            network_port_object.fdSubscriptionLifetime = args.ttl

        # maybe this is a BBMD
        if args.bbmd is not None:
            network_port_object.bacnetIPMode = IPMode.bbmd
            network_port_object.bbmdAcceptFDRegistrations = True  # Boolean
            network_port_object.bbmdForeignDeviceTable = []  # ListOf(FDTEntry)

            # populate the BDT
            bdt = []
            for addr in args.bbmd:
                bdt_entry = BDTEntry(addr)
                if _debug:
                    Application._debug("    - bdt_entry: %r", bdt_entry)
                bdt.append(bdt_entry)
            network_port_object.bbmdBroadcastDistributionTable = bdt

        # continue the build process
        return cls.from_object_list(
            [device_object, network_port_object],
            device_info_cache=device_info_cache,
            router_info_cache=router_info_cache,
            aseID=aseID,
        )

    # -----

    def add_object(self, obj):
        """Add an object to the application."""
        if _debug:
            Application._debug("add_object %r", obj)

        # extract the object name and identifier
        object_name = obj.objectName
        if not object_name:
            raise RuntimeError("object name required")
        object_identifier = obj.objectIdentifier
        if not object_identifier:
            raise RuntimeError("object identifier required")

        # make sure it hasn't already been defined
        if object_name in self.objectName:
            raise RuntimeError("already an object with name %r" % (object_name,))
        if object_identifier in self.objectIdentifier:
            raise RuntimeError(
                "already an object with identifier %r" % (object_identifier,)
            )

        # now put it in local dictionaries
        self.objectName[object_name] = obj
        self.objectIdentifier[object_identifier] = obj

        # let the object know which application it belongs to
        obj._app = self

        # if this is the device object, save a reference to it
        if isinstance(obj, DeviceObject):
            if self.device_object:
                raise RuntimeError("existing device object %r", (self.device_object,))
            self.device_object = obj

        # local objects finish their initialization once they are part of the
        # application, like linking to their notification class object
        self._start_post_init(obj)

        if isinstance(obj, NetworkPortObject):
            if obj.protocolLevel != ProtocolLevel.bacnetApplication:
                pass
            elif obj.networkType == NetworkType.ipv4:
                link_address = obj.address
                if _debug:
                    Application._debug("     - link_address: %r", link_address)

                if obj.bacnetIPMode == IPMode.normal:
                    link_layer = NormalLinkLayer_ipv4(link_address)
                    if _debug:
                        Application._debug("     - link_layer: %r", link_layer)

                elif obj.bacnetIPMode == IPMode.foreign:
                    link_layer = ForeignLinkLayer_ipv4(link_address)
                    if _debug:
                        Application._debug("     - link_layer: %r", link_layer)

                    # start the registration process
                    link_layer.register(
                        obj.fdBBMDAddress.address, obj.fdSubscriptionLifetime
                    )

                elif obj.bacnetIPMode == IPMode.bbmd:
                    link_layer = BBMDLinkLayer_ipv4(link_address)
                    if _debug:
                        Application._debug("     - link_layer: %r", link_layer)

                    for bdt_entry in obj.bbmdBroadcastDistributionTable:
                        if _debug:
                            Application._debug("     - bdt_entry: %r", bdt_entry)

                        link_layer.add_peer(bdt_entry.address)

                else:
                    raise NotImplementedError(f"{obj.bacnetIPMode}")

                # capture the bound address before sending stuff
                # link_layer.server._transport_tasks.append(
                #     asyncio.create_task(self.capture_bound_address(obj, link_layer))
                # )

                # save a reference from the object to the link layer, maybe
                # this will be deleted (in which case it will be closed)
                self.link_layers[obj.objectIdentifier] = link_layer

                # let the NSAP know about this link layer
                if obj.networkNumber == 0:
                    self.nsap.bind(link_layer, address=link_address)
                else:
                    self.nsap.bind(
                        link_layer, net=obj.networkNumber, address=link_address
                    )

            elif obj.networkType == NetworkType.ipv6:
                raise NotImplementedError("IPv6")

            elif obj.networkType == NetworkType.virtual:
                link_address = obj.address
                if _debug:
                    Application._debug("     - link_address: %r", link_address)

                link_layer = VirtualLinkLayer(link_address, obj.networkInterfaceName)
                if _debug:
                    Application._debug("     - link_layer: %r", link_layer)

                # save a reference from the object to the link layer, maybe
                # this will be deleted (in which case it will be closed)
                self.link_layers[obj.objectIdentifier] = link_layer

                # let the NSAP know about this link layer
                if obj.networkNumber == 0:
                    self.nsap.bind(link_layer, address=link_address)
                else:
                    self.nsap.bind(
                        link_layer, net=obj.networkNumber, address=link_address
                    )

            elif obj.networkType == NetworkType.secureConnect:
                # imported here so 'websockets' remains an optional dependency
                from .sc.link import SCNodeLinkLayer, connector_options
                from .sc.tls import require_wss

                # the device UUID comes from the device object
                if self.device_object is None:
                    raise RuntimeError(
                        "add the device object before a secure-connect network port"
                    )

                # the VMAC should be stable across restarts, peers cache it,
                # so a generated one is written back to be saved
                if obj.macAddress:
                    if not SecureConnectAddress.is_device_vmac(bytes(obj.macAddress)):
                        raise RuntimeError(
                            f"{obj.objectIdentifier} macAddress"
                            f" {bytes(obj.macAddress).hex()} is not a valid VMAC,"
                            " X'000000000000' and X'FFFFFFFFFFFF' are reserved"
                        )
                    link_address = SecureConnectAddress(bytes(obj.macAddress))
                else:
                    link_address = SecureConnectAddress.random()
                    obj.macAddress = link_address.addrAddr
                    Application._warning(
                        "%s has no macAddress, generated VMAC %s, configure it to"
                        " keep it stable",
                        obj.objectIdentifier,
                        link_address,
                    )
                if _debug:
                    Application._debug("     - link_address: %r", link_address)

                # every BACnet/SC device requires a device UUID that is
                # maintained across restarts, same as the VMAC
                if self.device_object.deviceUUID:
                    device_uuid = uuid.UUID(bytes=bytes(self.device_object.deviceUUID))
                else:
                    device_uuid = uuid.uuid4()
                    self.device_object.deviceUUID = device_uuid.bytes
                    Application._warning(
                        "%s has no deviceUUID, generated %s, configure it to keep"
                        " it stable",
                        self.device_object.objectIdentifier,
                        device_uuid,
                    )

                # hub URIs, only "wss" is supported and the hub connector
                # does not initiate a connection to anything else
                if not obj.scPrimaryHubUri:
                    raise RuntimeError("scPrimaryHubUri is required for BACnet/SC")
                primary_hub_uri = str(obj.scPrimaryHubUri)
                require_wss(primary_hub_uri)
                failover_hub_uri = (
                    str(obj.scFailoverHubUri) if obj.scFailoverHubUri else None
                )
                if failover_hub_uri:
                    require_wss(failover_hub_uri)

                # BACnet/SC requires mutual TLS (Clause AB.7.4)
                ssl_context = self._sc_ssl_context(obj, server_side=False)

                # timeouts and message lengths configured on the port, and
                # the node switch for direct connections (Clause AB.4)
                try:
                    link_layer = SCNodeLinkLayer(
                        link_address,
                        device_uuid,
                        primary_hub_uri,
                        failover_hub_uri,
                        ssl_context=ssl_context,
                        **self._sc_direct_connect_options(obj),
                        **connector_options(obj),
                    )
                except ValueError as err:
                    raise RuntimeError(
                        f"{obj.objectIdentifier} direct connections: {err}"
                    ) from err
                if _debug:
                    Application._debug("     - link_layer: %r", link_layer)

                # the values in use are required properties of the port, write
                # them back, including defaults and limited values (Clause
                # 12.56, Table 12-71.8)
                connector = link_layer.connector
                obj.maxBvlcLengthAccepted = connector.maximum_bvlc_length
                obj.maxNpduLengthAccepted = connector.maximum_npdu_length
                obj.scMinimumReconnectTime = int(connector.minimum_reconnect_time)
                obj.scMaximumReconnectTime = int(connector.maximum_reconnect_time)
                obj.scConnectWaitTimeout = int(connector.connect_wait_timeout)
                obj.scDisconnectWaitTimeout = int(connector.disconnect_wait_timeout)
                obj.scHeartbeatTimeout = int(connector.heartbeat_timeout)
                obj.scFailoverHubUri = failover_hub_uri or ""
                if (obj.apduLength is None) and (
                    self.device_object.maxApduLengthAccepted is not None
                ):
                    obj.apduLength = self.device_object.maxApduLengthAccepted

                # reflect the hub connector state on the network port object
                obj.scHubConnectorState = SCHubConnectorState.noHubConnection

                def _update_connector_state(code, _obj=obj):
                    _obj.scHubConnectorState = SCHubConnectorState(code)

                link_layer.connector.on_connector_state_change = _update_connector_state

                # the port can also perform the hub function (Clause AB.5.3)
                if obj.scHubFunctionEnable:
                    link_layer.hub_function = self._sc_hub_function(
                        obj, link_layer, device_uuid
                    )

                # and keep the direct connection properties up to date
                if link_layer.switch is not None:
                    self._sc_direct_connect_status(obj, link_layer)

                self.link_layers[obj.objectIdentifier] = link_layer

                # let the NSAP know about this link layer
                if obj.networkNumber == 0:
                    self.nsap.bind(link_layer, address=link_address)
                else:
                    self.nsap.bind(
                        link_layer, net=obj.networkNumber, address=link_address
                    )

                # a VMAC collision means a new Random-48 VMAC, which is also
                # the address of the network adapter and the port
                def _update_vmac(vmac, _obj=obj, _link_layer=link_layer):
                    _obj.macAddress = vmac.addrAddr
                    for adapter in self.nsap.adapters.values():
                        if adapter.clientPeer is _link_layer:
                            adapter.adapterAddr = vmac

                link_layer.on_vmac_change = _update_vmac

                # a new key pair and CSR, and new certificates waiting for
                # activate_changes() (Clause 12.56)
                self._sc_certificate_management(obj, device_uuid)

                # start maintaining the hub connection
                link_layer.start()

            else:
                raise NotImplementedError(f"{obj.networkType}")

        elif isinstance(obj, StandardNetworkPortObject):
            # a network port of the standard class only describes a port,
            # it doesn't have what's needed to make a link layer (#98)
            Application._warning(
                "%s is a %s.%s, not a bacpypes3.local.networkport.NetworkPortObject,"
                " so it has no link layer",
                obj.objectIdentifier,
                type(obj).__module__,
                type(obj).__name__,
            )

        # a schedule object is interpreted by its _post_init() once the
        # objects it writes to have been added, see _start_post_init()

    # async def capture_bound_address(self, network_port_object, link_layer):
    #     if _debug:
    #         Application._debug("capture_bound_address %r %r", network_port_object, link_layer)
    #
    #     print(f"\n>>> {link_layer.server = } {dir(link_layer.server)}\n")

    def delete_object(self, obj):
        """Add an object to the local collection."""
        if _debug:
            Application._debug("delete_object %r", obj)

        # if this is the device object clear out the reference
        if obj is self.device_object:
            raise RuntimeError("do not delete the device object")

        # extract the object name and identifier
        object_name = obj.objectName
        object_identifier = obj.objectIdentifier

        # delete it from the application
        del self.objectName[object_name]
        del self.objectIdentifier[object_identifier]

        # the subscriptions to changes of the object end with it
        self._cancel_object_subscriptions(object_identifier)

        # give the object a chance to stop timers and release resources
        obj._pre_delete()

        # let the object knows it's no longer associated with an application
        obj._app = None

        if isinstance(obj, NetworkPortObject):
            link_layer = self.link_layers.get(obj.objectIdentifier, None)
            if _debug:
                Application._debug("     - link_layer: %r", link_layer)
            if link_layer:
                self._close_link_layer(link_layer)
                del self.link_layers[obj.objectIdentifier]

    def _cancel_object_subscriptions(self, object_identifier: ObjectIdentifier) -> None:
        """
        Cancel the COV subscriptions to a local object and their lifetime
        timers, the change detection is removed with the last one.
        """
        cov_detection = self._cov_detections.get(object_identifier, None)
        if cov_detection is None:
            return
        if _debug:
            Application._debug(
                "    - cancel %d subscriptions", len(cov_detection.cov_subscriptions)
            )

        for cov in list(cov_detection.cov_subscriptions):
            self.cancel_subscription(cov)

    def _sc_ssl_context(
        self,
        obj: NetworkPortObject,
        server_side: bool,
        private_key: Optional[str] = None,
    ) -> _Any:
        """
        The SSL context for a secure-connect network port, for initiating
        connections or, with server_side, accepting them for the hub function.
        In order:

        - a context supplied on the object, `_ssl_context` or
          `_hub_ssl_context` (a leading underscore stores it as plain data
          outside the property system),
        - the File objects referenced by Operational_Certificate_File and
          Issuer_Certificate_Files (Clause 12.56), with the private key file
          from the settings, or `private_key`, the key is not a BACnet object,
        - the PEM files in the settings.
        """
        from .sc.tls import create_ssl_context, create_ssl_context_from_pem

        ssl_context = getattr(
            obj, "_hub_ssl_context" if server_side else "_ssl_context", None
        )
        if ssl_context is not None:
            return ssl_context

        if obj.operationalCertificateFile:
            certificate = self._sc_file_data(
                obj.operationalCertificateFile, "operationalCertificateFile"
            )
            issuers = [
                self._sc_file_data(objid, "issuerCertificateFiles")
                for objid in (obj.issuerCertificateFiles or [])
            ]
            private_key = private_key or settings.sc_private_key
            if not private_key:
                raise RuntimeError(
                    "BACnet/SC requires the private key for the operational"
                    " certificate, use --sc-key or BACPYPES_SC_PRIVATE_KEY"
                )
            try:
                return create_ssl_context_from_pem(
                    certificate,
                    private_key,
                    issuers,
                    server_side=server_side,
                )
            except (OSError, ValueError) as err:
                raise RuntimeError(
                    f"BACnet/SC credentials of {obj.objectIdentifier} (private"
                    f" key {private_key!r}): {err}"
                ) from err

        credentials = (
            settings.sc_operational_certificate,
            settings.sc_private_key,
            settings.sc_issuer_certificates,
        )
        if not all(credentials):
            raise RuntimeError(
                "BACnet/SC requires the operational certificate, private key and"
                " issuer certificates, as File objects referenced by the network"
                " port, or use --sc-cert, --sc-key and --sc-ca or the"
                " BACPYPES_SC_* environment variables"
            )
        try:
            return create_ssl_context(*credentials, server_side=server_side)
        except (OSError, ValueError) as err:
            raise RuntimeError(
                "BACnet/SC credentials (certificate %r, key %r, issuer"
                " certificates %r): %s" % (*credentials, err)
            ) from err

    def _sc_certificate_management(
        self, obj: NetworkPortObject, device_uuid: uuid.UUID
    ) -> None:
        """
        For a secure-connect port with its certificates in File objects and
        its private key in a file, with the 'cryptography' package:

        - writing the operational or issuer certificate File objects sets
          Changes_Pending, activate_changes() checks and uses them,
        - the port supports the VALIDATE_CHANGES command, which makes the
          same checks and puts the result in Command_Validation_Result,
        - the port supports the DISCARD_CHANGES command, which puts back the
          file data of those File objects from when Changes_Pending was last
          FALSE,
        - the port supports the GENERATE_CSR_FILE command when it has a local
          Certificate_Signing_Request_File: a new key pair waits in the key
          file with a '.pending' suffix until its certificate is activated.

        Clause 12.56.
        """
        if (
            (not obj.operationalCertificateFile)
            or (not settings.sc_private_key)
            or (getattr(obj, "_ssl_context", None) is not None)
        ):
            return
        try:
            from .sc import certificate as sc_certificate
        except ImportError:
            if _debug:
                Application._debug("    - no certificate management")
            return

        # the private key file in use, and the operational certificate, the
        # subject of a new CSR
        obj._sc_private_key = settings.sc_private_key
        obj._sc_active_certificate = self._sc_file_data(
            obj.operationalCertificateFile, "operationalCertificateFile"
        )

        # writing the certificate File objects sets Changes_Pending, except
        # when DISCARD_CHANGES puts back their file data
        obj._sc_discarding = False

        def _changes_pending(old: bytes, new: bytes, _obj=obj) -> None:
            if not _obj._sc_discarding:
                _obj.changesPending = True

        certificate_files: List[FileObject] = []
        for objid in [
            obj.operationalCertificateFile,
            *(obj.issuerCertificateFiles or []),
        ]:
            file_object = self.objectIdentifier.get(objid, None)
            if isinstance(file_object, FileObject):
                file_object.add_data_monitor(_changes_pending)
                certificate_files.append(file_object)
        if obj.changesPending is None:
            obj.changesPending = False

        # the file data when Changes_Pending was last FALSE, at startup and
        # after each activation
        obj._sc_baseline = {
            file_object.objectIdentifier: file_object.data
            for file_object in certificate_files
        }

        async def _discard_changes(_obj=obj) -> None:
            """Put back the file data from when Changes_Pending was last
            FALSE (Clause 12.56.17).  The pending key and the CSR of
            GENERATE_CSR_FILE are not changes, they stay."""
            _obj._sc_discarding = True
            try:
                for file_object in certificate_files:
                    baseline = _obj._sc_baseline.get(file_object.objectIdentifier)
                    if baseline is not None:
                        file_object.set_data(baseline)
            finally:
                _obj._sc_discarding = False
            _obj.changesPending = False

        obj.set_command_handler(NetworkPortCommand.discardChanges, _discard_changes)

        # VALIDATE_CHANGES makes the checks of ACTIVATE_CHANGES and changes
        # nothing, the result is in Command_Validation_Result, which is
        # present when the command is supported (Clause 12.56.18)
        def _health(error: Optional[ExecutionError] = None) -> Health:
            if error is None:
                return Health(
                    timestamp=DateTime.now(),
                    result=ErrorType(errorClass="object", errorCode="success"),
                )
            health = Health(
                timestamp=DateTime.now(),
                result=ErrorType(
                    errorClass=error.errorClass, errorCode=error.errorCode
                ),
                property="operationalCertificateFile",
            )
            reason = getattr(error, "reason", "")
            if reason:
                health.details = reason
            return health

        async def _validate_changes(_obj=obj) -> None:
            try:
                self._sc_prepare_changes(_obj, self.link_layers[_obj.objectIdentifier])
            except ExecutionError as err:
                _obj.commandValidationResult = _health(err)
            else:
                _obj.commandValidationResult = _health()

        obj.commandValidationResult = _health()
        obj.set_command_handler(NetworkPortCommand.validateChanges, _validate_changes)

        csr_file = self.objectIdentifier.get(obj.certificateSigningRequestFile, None)
        if not isinstance(csr_file, FileObject) or csr_file.record_access:
            return
        instance = self.device_object.objectIdentifier[1]

        async def _generate_csr_file(_obj=obj, _csr_file=csr_file) -> None:
            """A new key pair and a CSR for it, with the subject of the active
            certificate (Clause 12.56.100)."""
            key = sc_certificate.generate_private_key()
            subject = sc_certificate.csr_subject(
                _obj._sc_active_certificate,
                f"BACnet/SC device {instance} {device_uuid}",
            )
            csr = sc_certificate.certificate_signing_request(key, subject)
            sc_certificate.write_private_key(
                _obj._sc_private_key + sc_certificate.PENDING_KEY_SUFFIX,
                sc_certificate.private_key_pem(key),
            )
            _csr_file.set_data(csr)

        obj.set_command_handler(NetworkPortCommand.generateCsrFile, _generate_csr_file)

    async def activate_changes(self) -> None:
        """
        Activate the pending changes of the network ports, the ones with
        Changes_Pending TRUE, as ReinitializeDevice ACTIVATE_CHANGES does
        (Clause 16.4).  For a secure-connect port that is a new operational
        certificate or new issuer certificates: the operational certificate
        is checked against the new private key from GENERATE_CSR_FILE, if
        there is one, and the one in use (Clause 12.56), a failed check
        raises an ExecutionError with the SECURITY error class.  Every port
        is checked before any of them changes.  Then the new key replaces
        the one in use, and the connections are re-established with the new
        credentials (Clause AB.7.4.1.3).
        """
        if _debug:
            Application._debug("activate_changes")

        for apply in self.prepare_changes():
            await apply()

    def prepare_changes(self) -> List[Callable[[], Awaitable[None]]]:
        """
        Check the pending changes of the network ports, raising an
        ExecutionError if they can't be activated, and return a function
        for each port that activates them.  Nothing changes until they are
        called, ReinitializeDevice calls them after its Result(+) is sent.
        """
        if _debug:
            Application._debug("prepare_changes")

        changes: List[Callable[[], Awaitable[None]]] = []
        for objid, link_layer in list(self.link_layers.items()):
            obj = self.objectIdentifier.get(objid, None)
            if (obj is None) or (not obj.changesPending):
                continue
            if (obj.networkType == NetworkType.secureConnect) and getattr(
                obj, "_sc_private_key", None
            ):
                changes.append(self._sc_prepare_changes(obj, link_layer))
        return changes

    def _sc_prepare_changes(
        self, obj: NetworkPortObject, link_layer: _Any
    ) -> Callable[[], Awaitable[None]]:
        """Check the certificates of a secure-connect port and build the new
        SSL contexts, return the function that uses them."""
        from .sc import certificate as sc_certificate

        try:
            certificate = self._sc_file_data(
                obj.operationalCertificateFile, "operationalCertificateFile"
            )
            issuers = [
                self._sc_file_data(objid, "issuerCertificateFiles")
                for objid in (obj.issuerCertificateFiles or [])
            ]
        except RuntimeError as err:
            Application._warning("%s: %s", obj.objectIdentifier, err)
            raise ExecutionError("property", "invalidConfigurationData") from err

        # what DISCARD_CHANGES puts back once these are activated
        baseline = {obj.operationalCertificateFile: certificate}
        baseline.update(zip(obj.issuerCertificateFiles or [], issuers))

        # the new key from GENERATE_CSR_FILE, if there is one, then the one
        # in use
        private_key = obj._sc_private_key
        key_paths = [private_key + sc_certificate.PENDING_KEY_SUFFIX, private_key]
        keys = []
        for path in key_paths:
            try:
                with open(path, "rb") as key_file:
                    keys.append(key_file.read())
            except FileNotFoundError:
                keys.append(b"")
        index = sc_certificate.check_operational_certificate(certificate, keys, issuers)
        key_path = key_paths[index]
        if _debug:
            Application._debug("    - key_path: %r", key_path)

        # the new contexts, before anything changes
        try:
            ssl_context = self._sc_ssl_context(obj, False, private_key=key_path)
            server_ssl_context = None
            if (link_layer.hub_function is not None) or (
                (link_layer.switch is not None)
                and (link_layer.switch.acceptor is not None)
            ):
                server_ssl_context = self._sc_ssl_context(
                    obj, True, private_key=key_path
                )
        except RuntimeError as err:
            Application._warning("%s: %s", obj.objectIdentifier, err)
            raise ExecutionError("security", "certificateInvalid") from err

        async def apply() -> None:
            if _debug:
                Application._debug("activate %r", obj.objectIdentifier)
            if index == 0:
                os.replace(key_path, private_key)
            obj._sc_active_certificate = certificate
            obj._sc_baseline = baseline
            obj.changesPending = False
            await link_layer.restart(ssl_context, server_ssl_context)

        return apply

    def _sc_file_data(self, objid: ObjectIdentifier, property_name: str) -> bytes:
        """The data of a local File object referenced by a network port."""
        file_object = self.objectIdentifier.get(objid, None)
        data = getattr(file_object, "data", None)
        if data is None:
            raise RuntimeError(f"{property_name}: no local File object {objid}")
        return bytes(data)

    def _sc_hub_function(
        self, obj: NetworkPortObject, link_layer: _Any, device_uuid: uuid.UUID
    ) -> _Any:
        """Create the hub function of a secure-connect network port and keep
        the hub function properties up to date (Clause 12.56)."""
        from .sc.hub import SCHubFunction

        connector = link_layer.connector
        try:
            hub_function = SCHubFunction(
                self._sc_ssl_context(obj, server_side=True),
                str(obj.scHubFunctionBinding or ""),
                device_uuid,
                local_vmac=lambda: link_layer.local_vmac,
                maximum_bvlc_length=connector.maximum_bvlc_length,
                maximum_npdu_length=connector.maximum_npdu_length,
                connect_wait_timeout=connector.connect_wait_timeout,
                disconnect_wait_timeout=connector.disconnect_wait_timeout,
            )
        except ValueError as err:
            raise RuntimeError(f"{obj.objectIdentifier} hub function: {err}") from err

        # required with the hub function (Table 12-71.8)
        if obj.scHubFunctionAcceptUris is None:
            obj.scHubFunctionAcceptUris = []
        obj.scHubFunctionConnectionStatus = []
        obj.scFailedConnectionRequests = []

        def _update_status(connection_status, failed_requests, _obj=obj):
            _obj.scHubFunctionConnectionStatus = connection_status
            _obj.scFailedConnectionRequests = self._sc_failed_requests(link_layer)

        hub_function.on_status_change = _update_status
        return hub_function

    def _sc_direct_connect_options(self, obj: NetworkPortObject) -> Dict[str, _Any]:
        """The SCNodeLinkLayer keyword arguments for direct connections, and
        the properties of a port that supports them (Clause 12.56, Table
        12-71.8)."""
        initiate = obj.scDirectConnectInitiateEnable
        accept = obj.scDirectConnectAcceptEnable
        if (initiate is None) and (accept is None):
            return {}

        # required if the port supports direct connections
        obj.scDirectConnectInitiateEnable = bool(initiate)
        obj.scDirectConnectAcceptEnable = bool(accept)
        if obj.scDirectConnectAcceptUris is None:
            obj.scDirectConnectAcceptUris = []
        obj.scDirectConnectConnectionStatus = []
        if not (initiate or accept):
            return {}

        options: Dict[str, _Any] = {
            "direct_connect_initiate": bool(initiate),
            "direct_connect_accept": bool(accept),
        }
        if accept:
            if obj.scFailedConnectionRequests is None:
                obj.scFailedConnectionRequests = []
            options["direct_connect_binding"] = str(obj.scDirectConnectBinding or "")
            options["direct_connect_accept_uris"] = [
                str(uri) for uri in obj.scDirectConnectAcceptUris
            ]
            options["server_ssl_context"] = self._sc_ssl_context(obj, server_side=True)
        return options

    def _sc_direct_connect_status(
        self, obj: NetworkPortObject, link_layer: _Any
    ) -> None:
        """Keep SC_Direct_Connect_Connection_Status and the failed connection
        requests of the port up to date (Clause 12.56)."""

        def _update_status(connection_status, failed_requests, _obj=obj):
            _obj.scDirectConnectConnectionStatus = connection_status
            if link_layer.switch.accept_enabled:
                _obj.scFailedConnectionRequests = self._sc_failed_requests(link_layer)

        link_layer.switch.on_status_change = _update_status

    def _sc_failed_requests(self, link_layer: _Any) -> List[_Any]:
        """SC_Failed_Connection_Requests has the failed requests of both the
        hub function and the accepted direct connections of the port."""
        failed: List[_Any] = []
        if link_layer.hub_function is not None:
            failed.extend(link_layer.hub_function.failed_requests)
        if link_layer.switch is not None:
            failed.extend(link_layer.switch.failed_requests)
        return failed

    def _close_link_layer(self, link_layer) -> None:
        """Close a link layer.  Some link layers (e.g. BACnet/SC) close
        asynchronously, make sure the returned coroutine runs to completion
        rather than being dropped."""
        result = link_layer.close()
        if not asyncio.iscoroutine(result):
            return

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is None:
            asyncio.run(result)
            return

        # the event loop only keeps a weak reference to tasks
        task = loop.create_task(result)
        self._closing_tasks.add(task)
        task.add_done_callback(self._closing_tasks.discard)

    def get_object_id(self, objid):
        """Return a local object or None."""
        return self.objectIdentifier.get(objid, None)

    def get_object_name(self, objname):
        """Return a local object or None."""
        return self.objectName.get(objname, None)

    def iter_objects(self):
        """Iterate over the objects."""
        return iter(self.objectIdentifier.values())

    # -----

    def get_services_supported(self):
        """Return a ServicesSupported bit string based in introspection, look
        for helper methods that match confirmed and unconfirmed services."""
        if _debug:
            Application._debug("get_services_supported")

        services_supported = ServicesSupported([])

        # the confirmed and unconfirmed service choices overlap, so each one
        # is translated into a bit by the name of the service
        for service_types, service_choice_class in (
            (confirmed_request_types, ConfirmedServiceChoice),
            (unconfirmed_request_types, UnconfirmedServiceChoice),
        ):
            for service_choice, service_request_class in service_types.items():
                service_helper = "do_" + service_request_class.__name__
                if not hasattr(self, service_helper):
                    continue

                # services removed from the standard (like authenticate) do
                # not have a bit
                _key = service_choice_class(service_choice).attr
                choice = getattr(services_supported, _key, None)
                if choice is None:
                    if _debug:
                        Application._debug("    - no bit for %r", _key)
                    continue

                services_supported[choice] = 1

        # return the bit list
        return services_supported

    # -----

    async def get_device_info(self, addr: Union[Address, int]) -> Optional[DeviceInfo]:
        if _debug:
            Application._debug("get_device_info %r", addr)

        # redirect to the cache
        device_info = await self.device_info_cache.get_device_info(addr)
        if _debug:
            DeviceInfoCache._debug("    - device_info: %r", device_info)

        return device_info

    async def get_vendor_info(
        self,
        *,
        device_instance: Optional[int] = None,
        device_address: Optional[Address] = None,
        vendor_identifier: Optional[int] = None,
    ) -> VendorInfo:
        if _debug:
            Application._debug(
                "get_vendor_info device_instance=%r device_address=%r vendor_identifier=%r",
                device_instance,
                device_address,
                vendor_identifier,
            )

        # vendor identifier provided
        if vendor_identifier is not None:
            pass

        # look for device information to get the vendor identifier
        elif (device_address is not None) or (device_instance is not None):
            device_info = await self.device_info_cache.get_device_info(
                device_address or device_instance
            )
            if _debug:
                Application._debug("    - device_info: %r", device_info)

            if device_info:
                vendor_identifier = device_info.vendor_identifier
            else:
                # defaults to ASHRAE
                vendor_identifier = 0

        else:
            raise RuntimeError("parameter expected")

        # get the vendor information from the "registered" vendors
        vendor_info = get_vendor_info(vendor_identifier)
        if _debug:
            Application._debug("    - vendor_info: %r", vendor_info)

        return vendor_info

    async def parse_object_identifier(
        self,
        arg: Union[int, str, tuple],
        *,
        device_instance: Optional[int] = None,
        device_address: Optional[Address] = None,
        vendor_identifier: Optional[int] = 0,
        vendor_info: Optional[VendorInfo] = None,
    ) -> ObjectIdentifier:
        if _debug:
            Application._debug("parse_object_identifier %r", arg)

        # maybe the context was provided
        if not vendor_info:
            vendor_info = await self.get_vendor_info(
                device_instance=device_instance,
                device_address=device_address,
                vendor_identifier=vendor_identifier,
            )
        if _debug:
            Application._debug("    - vendor_info: %r", vendor_info)

        if isinstance(arg, tuple):
            if len(arg) != 2:
                raise ValueError("2-tuple expected")
            obj_type, obj_instance = arg

            if isinstance(obj_type, (int, str)):
                obj_type = vendor_info.object_type(obj_type)

            if isinstance(obj_instance, str):
                obj_instance = int(obj_instance, base=0)
            elif isinstance(obj_instance, bool) or (not isinstance(obj_instance, int)):
                raise TypeError("invalid instance type")

            if (obj_instance < 0) or (obj_instance > 4194303):
                raise ValueError("instance out of range")

        elif isinstance(arg, int):
            if arg < 0:
                raise ValueError("unsigned integer expected")

            obj_type, obj_instance = (arg >> 22), (arg & 0x3FFFFF)
            obj_type = vendor_info.object_type(obj_type)

        elif isinstance(arg, str):
            if "," in arg:
                arg = arg.split(",")
            elif ":" in arg:
                arg = arg.split(":")
            if len(arg) != 2:
                raise ValueError("'type,instance' or 'type:instance' expected")
            obj_type, obj_instance = arg

            obj_type = vendor_info.object_type(obj_type)
            obj_instance = int(obj_instance, base=0)
            if (obj_instance < 0) or (obj_instance > 4194303):
                raise ValueError("instance out of range")

        else:
            raise TypeError()

        return ObjectIdentifier((obj_type, obj_instance))

    async def parse_property_reference(
        self,
        arg: Union[int, str, tuple],
        *,
        device_instance: Optional[int] = None,
        device_address: Optional[Address] = None,
        vendor_identifier: Optional[int] = 0,
        vendor_info: Optional[VendorInfo] = None,
    ) -> PropertyReference:
        if _debug:
            Application._debug(
                "parse_property_reference %r device_instance=%r device_address=%r vendor_identifier=%r vendor_info=%r",
                arg,
                device_instance,
                device_address,
                vendor_identifier,
                vendor_info,
            )

        rslt = PropertyReference()

        # maybe the context was provided
        if not vendor_info:
            vendor_info = await self.get_vendor_info(
                device_instance=device_instance,
                device_address=device_address,
                vendor_identifier=vendor_identifier,
            )
        if _debug:
            Application._debug("    - vendor_info: %r", vendor_info)

        # specific property enumeration
        if isinstance(arg, int):
            rslt.propertyIdentifier = vendor_info.property_identifier(arg)

        # property reference by name
        elif isinstance(arg, str):
            # split the property identifier and its index
            property_index_match = property_index_re.match(arg)
            if not property_index_match:
                raise ValueError(arg)

            (
                property_identifier,
                property_array_index,
            ) = property_index_match.groups()
            if _debug:
                Application._debug(
                    "    - property_identifier, property_array_index= %r, %r",
                    property_identifier,
                    property_array_index,
                )
            # property identifier is an int or a name
            if property_identifier.isdigit():
                rslt.propertyIdentifier = vendor_info.property_identifier(
                    int(property_identifier)
                )
            else:
                # translate the string
                rslt.propertyIdentifier = vendor_info.property_identifier(
                    property_identifier
                )

            # array index is an int
            if property_array_index is not None:
                rslt.propertyArrayIndex = int(property_array_index)

        elif isinstance(arg, tuple) and (len(arg) == 2):
            property_identifier, property_array_index = arg

            # look up the name 'some-property'
            if isinstance(property_identifier, str):
                # translate the string
                rslt.propertyIdentifier = vendor_info.property_identifier(
                    property_identifier
                )

            # build something like (12, 4)
            elif isinstance(property_identifier, int):
                rslt.propertyIdentifier = vendor_info.property_identifier(
                    property_identifier
                )

            else:
                raise TypeError(arg)

            if not isinstance(property_array_index, int):
                raise TypeError(arg)
            rslt.propertyArrayIndex = property_array_index

        else:
            raise TypeError(arg)

        if _debug:
            Application._debug("    - rslt = %r", rslt)
        return rslt

    async def parse_object_property_reference(
        self,
        object_identifier: Union[int, str, tuple],
        property_reference: Union[int, str],
        *,
        device_instance: Optional[int] = None,
        device_address: Optional[Address] = None,
        vendor_identifier: Optional[int] = 0,
        vendor_info: Optional[VendorInfo] = None,
    ) -> ObjectPropertyReference:
        if _debug:
            Application._debug(
                "parse_object_property_reference %r %r device_instance=%r device_address=%r vendor_identifier=%r vendor_info=%r",
                object_identifier,
                property_reference,
                device_instance,
                device_address,
                vendor_identifier,
                vendor_info,
            )

        # maybe the context was provided
        if not vendor_info:
            vendor_info = await self.get_vendor_info(
                device_instance=device_instance,
                device_address=device_address,
                vendor_identifier=vendor_identifier,
            )
        if _debug:
            Application._debug("    - vendor_info: %r", vendor_info)

        # try the first bit
        object_identifier = await self.parse_object_identifier(
            object_identifier,
            vendor_info=vendor_info,
        )
        if _debug:
            Application._debug("    - object_identifier: %r", object_identifier)

        # try the second bit
        property_reference = await self.parse_property_reference(
            property_reference,
            vendor_info=vendor_info,
        )
        if _debug:
            Application._debug("    - property_reference: %r", property_reference)

        # mash them together
        return ObjectPropertyReference(
            objectIdentifier=object_identifier,
            propertyIdentifier=property_reference.propertyIdentifier,
            propertyArrayIndex=property_reference.propertyArrayIndex,
        )

    # -----

    def _start_post_init(self, obj: _Any) -> None:
        """
        Start the _post_init() of a local object in a task when the object has
        been added to the application, the task runs after the objects added
        with it are there to be referenced.  When the event loop isn't running
        yet it is started by the first of ready(), startup() or an
        add_object() with the loop running, see _start_deferred_post_init().
        """
        post_init = getattr(obj, "_post_init", None)
        if post_init is None:
            return

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            if _debug:
                Application._debug("    - no running loop, deferred _post_init")
            self._deferred_post_init.append(obj)
            return

        # the objects added before the loop was running start first
        self._start_deferred_post_init()

        obj._post_init_task = loop.create_task(post_init())

    def _start_deferred_post_init(self) -> None:
        """
        Start the _post_init() of the objects added before the event loop was
        running that are still part of the application.  They don't depend
        on the link layers, so they start even when ready() raises an OSError,
        and without startup(), which an application built by hand might not
        call.  There must be a running event loop.
        """
        if not self._deferred_post_init:
            return
        if _debug:
            Application._debug(
                "_start_deferred_post_init %d", len(self._deferred_post_init)
            )

        deferred, self._deferred_post_init = self._deferred_post_init, []
        for obj in deferred:
            if self.objectIdentifier.get(obj.objectIdentifier, None) is obj:
                self._start_post_init(obj)

    def _schedule_startup(self) -> None:
        """
        Run `startup()` in a task once the link layers are ready.  There
        must be a running event loop, an application built before the loop
        is running can await `ready()` and `startup()` itself.
        """
        if _debug:
            Application._debug("_schedule_startup")
        if self._startup_disabled or (self._startup_task is not None):
            return

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            if _debug:
                Application._debug("    - no running loop")
            return

        self._startup_task = loop.create_task(self._ready_startup())

    async def _ready_startup(self) -> None:
        """Wait for the link layers to be ready, then start up."""
        try:
            await self.ready()
        except OSError as err:
            # the application learns about this from its own ready() call
            if _debug:
                Application._debug("    - not ready: %r", err)
            return

        await self.startup()

    async def startup(self) -> None:
        """
        Called once the link layers are ready, the network layer announces
        the routes when the application is a router (Clause 6.6.2).
        """
        if _debug:
            Application._debug("startup")

        # objects added before the event loop was running
        self._start_deferred_post_init()

        nse = getattr(self, "nse", None)
        if nse is not None:
            await nse.startup()

    async def ready(self) -> None:
        """
        Wait for the link layers to be ready: the IPv4 and IPv6 sockets to
        be bound, and for BACnet/SC the hub function and direct connection
        listening sockets to be bound and the hub connection to be made.

        If a socket could not be bound within the `endpoint_retry_count`
        attempts, the OSError is raised, and if the first BACnet/SC hub
        connection could not be made within that many attempts, the
        ConnectionError (also an OSError) is raised.  With the default count
        of zero this keeps waiting while the link layers keep trying.

        The objects added before the event loop was running start first,
        they don't wait for the link layers.
        """
        if _debug:
            Application._debug("ready")

        self._start_deferred_post_init()

        # link layers that know when they are ready (BACnet/SC), the servers
        # of the other link layers, and the server of the stacks built
        # directly by the applications in bacpypes3.ipv4.app
        waiters = []
        for link_layer in self.link_layers.values():
            link_layer_ready = getattr(link_layer, "ready", None)
            if link_layer_ready is None:
                server = getattr(link_layer, "server", None)
                link_layer_ready = getattr(server, "ready", None)
            if link_layer_ready is not None:
                waiters.append(link_layer_ready)
        server_ready = getattr(getattr(self, "server", None), "ready", None)
        if server_ready is not None:
            waiters.append(server_ready)

        for waiter in waiters:
            if _debug:
                Application._debug("    - waiting: %r", waiter)
            await waiter()

    def close(self):
        """
        Close the applications link layer objects.  The transactions that are
        still running are aborted, an outstanding request raises an AbortPDU
        with reason other.
        """
        if _debug:
            Application._debug("close")

        # requests made from now on are not sent
        self._closed = True

        # nothing to start up
        if self._startup_task is not None:
            self._startup_task.cancel()
        self._deferred_post_init = []

        # stop what the objects are doing, like trend log polling and schedule,
        # event and COV subscription timers, they stay in the application but
        # it is no longer running
        for obj in list(self.objectIdentifier.values()):
            self._cancel_object_subscriptions(obj.objectIdentifier)
            try:
                obj._pre_delete()
            except Exception as err:
                Application._warning("%s _pre_delete: %r", obj.objectIdentifier, err)

        # stop refreshing the COV subscriptions this application made, their
        # contexts are left to be exited
        for context in list(getattr(self, "_cov_contexts", {}).values()):
            context.stop_refresh()

        self._abort_transactions()

        for link_layer in self.link_layers.values():
            if _debug:
                Application._debug("    - link_layer: %r", link_layer)
            self._close_link_layer(link_layer)

    def _abort_transactions(self) -> None:
        """
        Stop everything that would still be using the link layers after they
        are closed: requests waiting to be sent, retries and timeouts.
        """
        if _debug:
            Application._debug("_abort_transactions")

        for task in self._request_tasks:
            task.cancel()

        asap = getattr(self, "asap", None)
        if asap is not None:
            asap.abort_transactions()

        # there will be no answer to the outstanding requests
        for requests in self._requests.values():
            for apdu, future in requests:
                if not future.done():
                    future.set_exception(
                        AbortPDU(reason=AbortReason.other, context=apdu)
                    )

    # -----

    def request(self, apdu: APDU) -> APDUFuture:  # type: ignore[override]
        """
        This function is called by a subclass of Application when it has a
        confirmed or unconfirmed request to send.  It returns a future that
        will have the acknowledgement/error/reject/abort set as the result.

        If the APDU does not have an invoke ID set it will be assigned one, and
        it will be reassigned to a new one if there is already an outstanding
        request with the same one.

        There is no throttling of the number of outstanding requests, but
        when all 256 invoke IDs for the destination are in use the future is
        set to an AbortPDU with reason out-of-resources.

        After close() nothing is sent: the future of a confirmed request is set
        to an AbortPDU with reason other, like the requests close() aborted.
        """
        if _debug:
            Application._debug("request %r", apdu)

        # create a future
        future = APDUFuture()
        if self._closed:
            if _debug:
                Application._debug("    - closed")
            if isinstance(apdu, UnconfirmedRequestPDU):
                future.set_result(None)
            elif isinstance(apdu, ConfirmedRequestPDU):
                future.set_exception(AbortPDU(reason=AbortReason.other, context=apdu))
            else:
                raise TypeError("APDU expected")
            return future

        if isinstance(apdu, UnconfirmedRequestPDU):
            future.set_result(None)

        elif isinstance(apdu, ConfirmedRequestPDU):
            pdu_destination = apdu.pduDestination
            assert pdu_destination

            # make sure the invoke ID is set
            if apdu.apduInvokeID is None:
                apdu.apduInvokeID = self.next_invoke_id
                self.next_invoke_id = (self.next_invoke_id + 1) % 256

            # check to see if there are any requests for this destination
            if pdu_destination in self._requests:
                # make sure the invoke ID isn't already being used
                used_invoke_ids: Set[int] = set(
                    pdu.apduInvokeID for pdu, fut in self._requests[pdu_destination]
                )

                # invoke IDs are 8 bits, so when all 256 are in use for this
                # destination there is no free one to find, refuse the request
                if len(used_invoke_ids) >= 256:
                    if _debug:
                        Application._debug("    - no free invoke ID")
                    future.set_exception(
                        AbortPDU(reason=AbortReason.outOfResources, context=apdu)
                    )
                    return future

                while apdu.apduInvokeID in used_invoke_ids:
                    apdu.apduInvokeID = self.next_invoke_id
                    self.next_invoke_id = (self.next_invoke_id + 1) % 256

                self._requests[pdu_destination].append((apdu, future))
            else:
                self._requests[pdu_destination] = [(apdu, future)]
            if _debug:
                Application._debug("    - _requests: %r", self._requests)

            # add a callback in case the request is canceled (timeout)
            future.add_done_callback(partial(self._request_done, apdu))
        else:
            raise TypeError("APDU expected")

        # create a task to send it
        task = asyncio.create_task(ApplicationServiceElement.request(self, apdu))
        if isinstance(apdu, ConfirmedRequestPDU):
            self._request_tasks.add(task)
        task.add_done_callback(self._request_task_done)

        return future

    def _request_task_done(self, task: asyncio.Task) -> None:
        """
        This function is called when a task sending a request is finished.
        When the send failed, for example through a link layer that is down,
        a confirmed request is retried and times out like any other.  The
        failure is logged as a warning rather than as an exception in a task
        that nothing waits for.
        """
        self._request_tasks.discard(task)
        if task.cancelled():
            return

        err = task.exception()
        if err is not None:
            Application._warning("request not sent: %r", err)

    def _request_done(self, apdu, future) -> None:
        """
        This function is called when the future that was created for sending
        a confirmed service request is completed or canceled.
        """
        if _debug:
            Application._debug("_request_done %r %r", apdu, future)

        # the apdu is a reference to the original request
        pdu_destination = apdu.pduDestination

        # check to see if there are any requests for this destination
        if pdu_destination not in self._requests:
            if _debug:
                Application._debug("    - not in _requests")
            return

        # find the apdu in the list
        requests = self._requests[pdu_destination]
        for indx, (pdu, fut) in enumerate(requests):
            if apdu is pdu:
                del requests[indx]
                break
        else:
            if _debug:
                Application._debug("    - not in _requests for source")
            return

        # see if the list is empty
        if not requests:
            del self._requests[pdu_destination]
        if _debug:
            Application._debug("    - removed from _requests")

    async def indication(self, apdu) -> None:  # type: ignore[override]
        """
        This function is called when the application service element has
        an incoming request that should be processed by the application.
        """
        if _debug:
            Application._debug("indication %r", apdu)

        # get a helper function
        helperName = "do_" + apdu.__class__.__name__
        helperFn = getattr(self, helperName, None)
        if _debug:
            Application._debug("    - helperFn: %r", helperFn)

        # only a confirmed request can be given a response - building any
        # of the error/reject/abort PDUs below calls context.apduInvokeID,
        # which unconfirmed requests (e.g. IAmRequest) don't have, so it
        # must not even be attempted for them. An exception raised while
        # processing an unconfirmed request is logged and otherwise
        # swallowed, matching the fact that BACnet has no way to reply to
        # one.
        is_confirmed_request = isinstance(apdu, ConfirmedRequestPDU)

        error_pdu: Optional[APDU] = None
        try:
            if not helperFn:
                if is_confirmed_request:
                    raise UnrecognizedService("no function %s" % (helperName,))
                return

            # pass the apdu on to the helper function
            await helperFn(apdu)
        except RejectException as err:
            if _debug:
                Application._debug("    - reject exception: %r", err)
            if is_confirmed_request:
                error_pdu = RejectPDU(reason=err.rejectReason, context=apdu)
            else:
                Application._exception(
                    "reject exception processing unconfirmed request: %r", err
                )

        except AbortException as err:
            if _debug:
                Application._debug("    - abort exception: %r", err)
            if is_confirmed_request:
                error_pdu = AbortPDU(reason=err.abortReason, context=apdu)
            else:
                Application._exception(
                    "abort exception processing unconfirmed request: %r", err
                )

        except ErrorSequence as err:
            # service-specific errors like WritePropertyMultipleError are
            # APDUs derived from BaseException, they need the response context
            # (destination, invoke ID) of the request
            if _debug:
                Application._debug("    - error sequence: %r", err)
            if is_confirmed_request:
                err.set_context(apdu)
                err.apduService = apdu.apduService
                error_pdu = err
            else:
                Application._exception(
                    "error sequence processing unconfirmed request: %r", err
                )

        except ExecutionError as err:
            if _debug:
                Application._debug("    - execution error: %r", err)
            if is_confirmed_request:
                error_pdu = Error(
                    service_choice=apdu.apduService,
                    errorClass=err.errorClass,
                    errorCode=err.errorCode,
                    context=apdu,
                )
            else:
                Application._exception(
                    "execution error processing unconfirmed request: %r", err
                )

        except Exception as err:
            Application._exception("exception: %r", err)
            if is_confirmed_request:
                error_pdu = Error(
                    service_choice=apdu.apduService,
                    errorClass="device",
                    errorCode="operationalProblem",
                    context=apdu,
                )

        if error_pdu and is_confirmed_request:
            if _debug:
                Application._debug("    - error_pdu: %r", error_pdu)
            await self.response(error_pdu)

    async def response(self, apdu: APDU) -> None:  # type: ignore[override]
        """This function is called by the application when it has a response to
        an incoming confirmed service."""
        if _debug:
            Application._debug("response %r", apdu)

        # double check the input is the right kind of APDU
        if not isinstance(
            apdu,
            (
                SimpleAckPDU,
                ComplexAckPDU,
                ErrorPDU,
                RejectPDU,
                AbortPDU,
            ),
        ):
            raise TypeError("apdu")

        # this is an ack, error, reject or abort
        await ApplicationServiceElement.response(self, apdu)

    async def confirmation(self, apdu: APDU) -> None:  # type: ignore[override]
        """This function is called when application is receiving the response
        from sending a confirmed service request."""
        if _debug:
            Application._debug("confirmation %r", apdu)
        assert apdu.pduSource

        # check to see if there are any requests for this address
        pdu_source = apdu.pduSource
        if pdu_source not in self._requests:
            if _debug:
                Application._debug("   - no requests")
            return

        # look for a matching invoke ID
        requests = self._requests[pdu_source]
        for indx, (request, future) in enumerate(requests):
            if request.apduInvokeID == apdu.apduInvokeID:
                break
        else:
            if _debug:
                Application._debug("   - no match")
            return
        if _debug:
            Application._debug("   - match: %s %s", str(request), str(future))

        if isinstance(apdu, (SimpleAckPDU, ComplexAckPDU)):
            # set the future value
            future.set_result(apdu)
        elif isinstance(apdu, (ErrorPDU, RejectPDU, AbortPDU)):
            # set the future exception
            future.set_exception(apdu)
        else:
            raise TypeError("apdu")
