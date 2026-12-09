"""
Network Port Object
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict, Optional, Union

from ..debugging import bacpypes_debugging, ModuleLogger
from ..errors import ExecutionError, ObjectError, PropertyError
from ..pdu import Address, LocalStation, IPv4Address, IPv6Address, SecureConnectAddress
from ..primitivedata import CharacterString, ObjectType

from ..basetypes import (
    NetworkNumberQuality,
    NetworkPortCommand,
    NetworkType,
    PropertyIdentifier,
)
from ..object import NetworkPortObject as _NetworkPortObject

from .object import Object as _Object

# some debugging
_debug = 0
_log = ModuleLogger(globals())

# this is for sample applications
_vendor_id = 999

# carries out a command written to the Command property
CommandHandler = Callable[[], Awaitable[None]]

# commands that can be written while Changes_Pending is TRUE (Clause 12.56.17)
_PENDING_COMMANDS = (
    NetworkPortCommand.discardChanges,
    NetworkPortCommand.validateChanges,
)


@bacpypes_debugging
class NetworkPortObject(_Object, _NetworkPortObject):
    """
    A local network port object.
    """

    _debug: Callable[..., None]

    objectType = ObjectType.networkPort

    # the supported commands, see set_command_handler()
    _command_handlers: Optional[Dict[NetworkPortCommand, CommandHandler]] = None

    def __init__(
        self, addr: Optional[Address, CharacterString] = None, *args, **kwargs
    ) -> None:
        if _debug:
            NetworkPortObject._debug("__init__ %r %r %r", addr, args, kwargs)

        if not addr:
            super().__init__(*args, **kwargs)
            return

        # make it an address of some kind
        if not isinstance(addr, Address):
            addr = Address(addr)

        # default values
        default_kwargs = {
            "statusFlags": [0, 0, 0, 0],
            "reliability": "no-fault-detected",
            "outOfService": False,
            "changesPending": False,
            "linkSpeed": 0.0,  # unknown
        }

        if isinstance(addr, IPv4Address):
            if _debug:
                NetworkPortObject._debug("    - IPv4")
            default_kwargs.update(
                {
                    "macAddress": addr.addrAddr,
                    "networkType": "ipv4",
                    "protocolLevel": "bacnet-application",
                    "bacnetIPMode": "normal",
                    "ipAddress": addr.addrAddr[:4],
                    "ipSubnetMask": addr.netmask.packed,
                    "bacnetIPUDPPort": addr.addrPort,
                    # ipDefaultGateway = netifaces.gateways()['default'][netifaces.AF_INET][0]
                    # ipDNSServer = [b"\x00" * 4]  # not available or not configured
                }
            )

        elif isinstance(addr, IPv6Address):
            if _debug:
                NetworkPortObject._debug("    - IPv6")
            default_kwargs.update(
                {
                    "macAddress": addr.addrAddr,
                    "networkType": "ipv6",
                    "protocolLevel": "bacnet-application",
                    "bacnetIPv6Mode": "normal",
                    "ipv6Address": addr.packed[:16],
                    "ipv6PrefixLength": addr._prefixlen,
                    "bacnetIPv6UDPPort": addr.addrPort,
                    # bacnetIPv6MulticastAddress = ? https://en.wikipedia.org/wiki/IPv6_address#Address_scopes
                    # ipv6DefaultGateway = ?
                    # ipv6DNSServer = [b"\x00" * 16]  # not available or not configured
                }
            )

        elif isinstance(addr, SecureConnectAddress):
            if _debug:
                NetworkPortObject._debug("    - BACnet/SC")
            default_kwargs.update(
                {
                    "macAddress": addr.addrAddr,
                    "networkType": "secureConnect",
                    "protocolLevel": "bacnet-application",
                }
            )

        else:
            raise TypeError("addr: IPv4, IPv6 or Secure Connect address expected")

        if addr.addrNet is None:
            default_kwargs.update(
                {
                    "networkNumber": 0,
                    "networkNumberQuality": NetworkNumberQuality.unknown,
                }
            )
        else:
            default_kwargs.update(
                {
                    "networkNumber": addr.addrNet,
                    "networkNumberQuality": NetworkNumberQuality.configured,
                }
            )

        """
            mode == foreign
                fdBBMDAddress: HostNPort
                fdSubscriptionLifetime: Unsigned16
            mode == bbmd
                bbmdBroadcastDistributionTable: ListOf(BDTEntry)
                bbmdAcceptFDRegistrations: Boolean
                bbmdForeignDeviceTable: ListOf(FDTEntry)
        """

        # allow kwargs override defaults
        default_kwargs.update(kwargs)

        super().__init__(*args, **default_kwargs)

    @property
    def address(self) -> Address:
        """
        Interpret the contents returning an Address that has all the
        tuples necessary for sockets.
        """
        if _debug:
            NetworkPortObject._debug("address(getter)")

        if self.networkType == NetworkType.ipv4:
            if _debug:
                NetworkPortObject._debug("    - IPv4")

            addr = ".".join(str(x) for x in self.ipAddress[:4])
            mask = ".".join(str(x) for x in self.ipSubnetMask)
            port = str(self.bacnetIPUDPPort)

            return IPv4Address(addr + "/" + mask + ":" + port)

        elif self.networkType == NetworkType.ipv6:
            if _debug:
                NetworkPortObject._debug("    - IPv6")
            raise NotImplementedError("no IPv6 yet")

        elif self.networkType == NetworkType.virtual:
            if _debug:
                NetworkPortObject._debug("    - virtual")

            return LocalStation(self.macAddress)

        return None

    #
    #   Command (Clause 12.56.17)
    #

    def set_command_handler(
        self, command: Union[NetworkPortCommand, int, str], handler: CommandHandler
    ) -> None:
        """Support a command: writing it to the Command property calls the
        handler, which carries it out.  The first supported command makes
        the Command property present, with the value IDLE."""
        if _debug:
            NetworkPortObject._debug("set_command_handler %r %r", command, handler)
        command = NetworkPortCommand(command)
        if command == NetworkPortCommand.idle:
            raise ValueError("idle is not a command")
        if self._command_handlers is None:
            self._command_handlers = {}
        self._command_handlers[command] = handler
        if self.command is None:
            self.command = NetworkPortCommand.idle

    async def write_property(  # type: ignore[override]
        self,
        attr: Union[int, str],
        value: Any,
        index: Optional[int] = None,
        priority: Optional[int] = None,
    ) -> None:
        if isinstance(attr, int):
            attr = PropertyIdentifier(attr).attr
        if attr == "command":
            await self._write_command(value, index)
            return
        await super().write_property(attr, value, index, priority)

    async def _write_command(self, value: Any, index: Optional[int]) -> None:
        """
        Validate the command, then set the Command property to it, carry it
        out, and set it back to IDLE.  The command is finished when the write
        completes; when a validation fails the Command property is unchanged.
        """
        if _debug:
            NetworkPortObject._debug("_write_command %r %r", value, index)
        if index is not None:
            raise PropertyError("propertyIsNotAnArray")
        try:
            command = NetworkPortCommand(value)
        except (TypeError, ValueError):
            raise PropertyError("valueOutOfRange") from None

        handlers = self._command_handlers or {}
        if (self.command is not None) and (self.command != NetworkPortCommand.idle):
            raise ObjectError("busy")
        if command == NetworkPortCommand.idle:
            raise PropertyError("valueOutOfRange")
        handler = handlers.get(command)
        if handler is None:
            raise PropertyError("optionalFunctionalityNotSupported")
        if self.changesPending and (command not in _PENDING_COMMANDS):
            raise PropertyError("invalidValueInThisState")

        self.command = command
        try:
            await handler()
        except ExecutionError:
            raise
        except Exception as err:
            NetworkPortObject._warning(
                "%s %s failed: %r", self.objectIdentifier, command, err
            )
            raise ExecutionError("device", "operationalProblem") from err
        finally:
            self.command = NetworkPortCommand.idle
