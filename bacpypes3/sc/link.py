#!/usr/bin/python

"""
BACnet/SC Node Link Layer

Composes the BACnet/SC node stack: the BVLL entity (service access point)
stacked on a BVLLCodec and a hub connector, with a node switch between them
when the node initiates or accepts direct connections (Clause AB.4).  This is
the SC analogue of the IPv4 NormalLinkLayer and is the object the
NetworkServiceAccessPoint binds to.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple

from ..comm import bind
from ..debugging import ModuleLogger, bacpypes_debugging
from ..pdu import SecureConnectAddress
from ..settings import settings
from .bvll import BVLLCodec
from .service import SCBVLLServiceAccessPoint, SCHubConnector
from .switch import SCNodeSwitch

if TYPE_CHECKING:
    from .hub import SCHubFunction

# some debugging
_debug = 0
_log = ModuleLogger(globals())


@bacpypes_debugging
class SCNodeLinkLayer(SCBVLLServiceAccessPoint):
    """
    Create a BACnet/SC node link layer mini-stack: the SC BVLL entity (parent
    class) down through the codec to the hub connector that maintains the
    (TLS-secured) WebSocket connection to the hub function.

    The client of an instance of this object (next up the stack) is a
    NetworkAdapter instance which references a NetworkServiceAccessPoint.
    """

    _debug: Any
    _exception: Any

    codec: BVLLCodec
    connector: SCHubConnector

    # the node switch, if the node initiates or accepts direct connections
    switch: Optional[SCNodeSwitch]

    # called with the new VMAC after a collision, so the owner (e.g. the
    # application) can update its references to the address
    on_vmac_change: Optional[Callable[[SecureConnectAddress], None]] = None

    # the hub function of the network port, if it performs one; the local
    # node connects to it like any other node (Clause AB.5.3)
    hub_function: Optional[SCHubFunction] = None
    _start_task: Optional[asyncio.Future] = None

    def __init__(
        self,
        vmac: SecureConnectAddress,
        device_uuid: uuid.UUID,
        primary_hub_uri: str,
        failover_hub_uri: Optional[str] = None,
        *,
        ssl_context: Any = None,
        direct_connect_initiate: bool = False,
        direct_connect_accept: bool = False,
        direct_connect_binding: Optional[str] = None,
        direct_connect_accept_uris: Optional[List[str]] = None,
        direct_connect_uris: Optional[Dict[bytes, List[str]]] = None,
        server_ssl_context: Any = None,
        **kwargs: Any,
    ) -> None:
        if _debug:
            SCNodeLinkLayer._debug(
                "__init__ %r %r %r %r",
                vmac,
                device_uuid,
                primary_hub_uri,
                failover_hub_uri,
            )
        SCBVLLServiceAccessPoint.__init__(self, vmac)

        # give up on the first hub connection after the endpoint retry count
        kwargs.setdefault("retry_count", settings.endpoint_retry_count)

        # create the codec and hub connector
        self.codec = BVLLCodec()
        self.connector = SCHubConnector(
            vmac,
            device_uuid,
            primary_hub_uri,
            failover_hub_uri,
            ssl_context=ssl_context,
            on_vmac_change=self._vmac_changed,
            **kwargs,
        )

        # stack the entity on the codec on the connector, with the node switch
        # between the codec and the connector for direct connections
        self.switch = None
        if direct_connect_initiate or direct_connect_accept:
            self.switch = SCNodeSwitch(
                self.connector,
                lambda: self.local_vmac,
                ssl_context=ssl_context,
                initiate=direct_connect_initiate,
                accept=direct_connect_accept,
                server_ssl_context=server_ssl_context,
                binding=direct_connect_binding,
                accept_uris=direct_connect_accept_uris,
                direct_connect_uris=direct_connect_uris,
            )
            bind(self, self.codec, self.switch, self.connector)  # type: ignore[arg-type]
        else:
            bind(self, self.codec, self.connector)  # type: ignore[arg-type]

        # one sequence of Message IDs for the node, the BVLL entity and the
        # connector both originate messages (Clause AB.3.1.3)
        self._next_message_id = self.connector._next_message_id  # type: ignore[method-assign]

    def _vmac_changed(self, vmac: SecureConnectAddress) -> None:
        """The connector regenerated the VMAC after a collision; keep the BVLL
        entity's address in sync."""
        if _debug:
            SCNodeLinkLayer._debug("_vmac_changed %r", vmac)
        self.local_vmac = vmac
        if self.switch is not None:
            # the direct connections were made with the old VMAC
            asyncio.ensure_future(self.switch.local_vmac_changed())
        if self.on_vmac_change is not None:
            self.on_vmac_change(vmac)

    def start(self) -> None:
        """Start the hub function and accepting direct connections, if the
        port does either, then start maintaining the hub connection."""
        if _debug:
            SCNodeLinkLayer._debug("start")
        if (self.hub_function is None) and (self.switch is None):
            self.connector.start()
        elif (self._start_task is None) or self._start_task.done():
            self._start_task = asyncio.ensure_future(self._start_servers())
            self._start_task.add_done_callback(self._start_servers_done)

    async def _start_servers(self) -> None:
        """Start the listeners, the binds are retried following the endpoint
        retry settings.  When a listening socket can't be bound the hub
        connection isn't started, the OSError is raised by ready()."""
        if self.hub_function is not None:
            try:
                await self.hub_function.start()
            except OSError:
                raise
            except Exception as err:
                SCNodeLinkLayer._exception("hub function did not start: %r", err)
        if self.switch is not None:
            try:
                await self.switch.start()
            except OSError:
                raise
            except Exception as err:
                SCNodeLinkLayer._exception(
                    "direct connections are not accepted: %r", err
                )
        self.connector.start()

    @staticmethod
    def _start_servers_done(task: asyncio.Future) -> None:
        """Retrieve the exception so it isn't reported as never retrieved
        when nothing waits for ready(), it is raised again by ready()."""
        if not task.cancelled() and (task.exception() is not None):
            if _debug:
                SCNodeLinkLayer._debug("    - listener error: %r", task.exception())

    async def ready(self) -> None:
        """
        Wait for the listening sockets of the hub function and direct
        connections, if the port has them, then for the hub connection.  A
        socket that could not be bound within the `endpoint_retry_count`
        attempts raises the OSError, and when the first hub connection could
        not be made within that many attempts the ConnectionError is raised.
        With the default count of zero this keeps waiting.
        """
        if _debug:
            SCNodeLinkLayer._debug("ready")
        if self._start_task is not None:
            await asyncio.shield(self._start_task)
        await self.connector.ready()

    async def close(self) -> None:
        """Close the direct connections, disconnect the local node, then stop
        the hub function."""
        if _debug:
            SCNodeLinkLayer._debug("close")
        if self._start_task is not None:
            await asyncio.gather(self._start_task, return_exceptions=True)
            self._start_task = None
        if self.switch is not None:
            await self.switch.close()
        await self.connector.close()
        if self.hub_function is not None:
            await self.hub_function.close()

    async def restart(
        self, ssl_context: Any = None, server_ssl_context: Any = None
    ) -> None:
        """Close every connection, use the new SSL contexts, if any, then
        start again.  When the effective operational certificate changes the
        connections are re-established (Clause AB.7.4.1.3)."""
        if _debug:
            SCNodeLinkLayer._debug("restart")
        await self.close()

        if ssl_context is not None:
            self.connector.ssl_context = ssl_context
            if self.switch is not None:
                # new direct connections take it from the switch
                self.switch.ssl_context = ssl_context
        if server_ssl_context is not None:
            if (self.switch is not None) and (self.switch.acceptor is not None):
                self.switch.acceptor.ssl_context = server_ssl_context
            if self.hub_function is not None:
                self.hub_function.ssl_context = server_ssl_context

        self.start()


# Network Port properties that configure the hub connector, the connector
# keyword, and the range the value is limited to (Clauses AB.6.1 to AB.6.3);
# None means no limit beyond being positive
NETWORK_PORT_CONNECTOR_OPTIONS: Tuple[
    Tuple[str, str, Optional[Tuple[int, int]]], ...
] = (
    ("scMinimumReconnectTime", "minimum_reconnect_time", (2, 300)),
    ("scMaximumReconnectTime", "maximum_reconnect_time", (2, 600)),
    ("scConnectWaitTimeout", "connect_wait_timeout", (5, 300)),
    ("scDisconnectWaitTimeout", "disconnect_wait_timeout", None),
    ("scHeartbeatTimeout", "heartbeat_timeout", (3, 300)),
    ("maxBvlcLengthAccepted", "maximum_bvlc_length", (1, 0xFFFF)),
    ("maxNpduLengthAccepted", "maximum_npdu_length", (1, 0xFFFF)),
)


@bacpypes_debugging
def connector_options(network_port: Any) -> Dict[str, Any]:
    """
    Return the SCHubConnector keyword arguments for the properties that are
    set on a secure-connect Network Port object.  Values outside the ranges
    the standard requires implementations to support are limited to them
    with a warning, and the maximum reconnect time is kept at or above the
    minimum.
    """
    if _debug:
        connector_options._debug("connector_options %r", network_port)

    options: Dict[str, Any] = {}
    for property_name, keyword, limits in NETWORK_PORT_CONNECTOR_OPTIONS:
        value = getattr(network_port, property_name, None)
        if value is None:
            continue
        value = int(value)

        low, high = limits if limits else (1, None)
        limited = max(value, low) if high is None else min(max(value, low), high)
        if limited != value:
            _log.warning("%s %s out of range, using %s", property_name, value, limited)
        options[keyword] = limited

    minimum = options.get("minimum_reconnect_time")
    maximum = options.get("maximum_reconnect_time")
    if (minimum is not None) and (maximum is not None) and (maximum < minimum):
        _log.warning(
            "scMaximumReconnectTime %s below scMinimumReconnectTime, using %s",
            maximum,
            minimum,
        )
        options["maximum_reconnect_time"] = minimum

    return options
