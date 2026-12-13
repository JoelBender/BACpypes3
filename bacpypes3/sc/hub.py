#!/usr/bin/python

"""
BACnet/SC Hub Function

The hub function accepts hub connections from the hub connectors of the nodes
of a BACnet/SC network, forwards unicast BVLC messages to the connection of
the destination node, and distributes broadcast BVLC messages to every other
connection (Clauses AB.5.1 and AB.5.3).  Each accepted connection runs the
accepting peer state machine (Clause AB.6.2.3).

The hub function is not part of the protocol stack of the device that hosts
it: it doesn't use a VMAC, nothing it receives goes up to the network layer,
and the local node connects to it with its own hub connector in the same
manner as a remote node (Clause AB.5.3).

The accepting side is shared with the node switch, which accepts direct
connections (Clause AB.4): SCConnectionAcceptor is the WebSocket server with
the accepting peer rules for Connect-Request messages, and AcceptedConnection
is the accepting peer state machine of one connection.
"""

from __future__ import annotations

import asyncio
import enum
import sys
import uuid
from asyncio.tasks import Task
from typing import Any, Callable, Dict, List, Optional, Tuple

import websockets
from websockets.asyncio.server import Server, ServerConnection, serve

from ..basetypes import (
    DateTime,
    ErrorClass,
    ErrorCode,
    ErrorType,
    HostNPort,
    SCConnectionState,
    SCFailedConnectionRequest,
    SCHubFunctionConnection,
)
from ..debugging import ModuleLogger, bacpypes_debugging
from ..pdu import SecureConnectAddress, VirtualAddress
from ..primitivedata import Date, Time
from ..settings import settings
from .bvll import (
    LPCI,
    LPDU,
    AddressResolution,
    AdvertisementSolicitation,
    ConnectAccept,
    ConnectRequest,
    DisconnectACK,
    DisconnectRequest,
    EncapsulatedNPDU,
    HeartbeatACK,
    HeartbeatRequest,
    HelloHeaderOption,
    ProprietaryMessage,
    Result,
)
from .service import (
    HUB_SUBPROTOCOL,
    WEBSOCKET_CLOSE_DATA_NOT_ACCEPTED,
    WEBSOCKET_CLOSE_POLICY_VIOLATION,
    WEBSOCKET_MAX_MESSAGE_SIZE,
    BVLCPeer,
    RawHeader,
    websocket_close_error,
)
from .tls import check_directly_signed

# some debugging
_debug = 0
_log = ModuleLogger(globals())

# the hub function forwards NPDUs of at least 1497 octets with up to 4192
# octets of destination and data options (Clause AB.5.1), plus the fixed
# header and both virtual addresses
HUB_MINIMUM_BVLC_LENGTH = 4 + 6 + 6 + 4192 + 1497
HUB_MINIMUM_NPDU_LENGTH = 1497

# control flags (Clause AB.2.2)
ORIGINATING_VMAC_FLAG = 0x08
DESTINATION_VMAC_FLAG = 0x04


def unspecified_datetime() -> DateTime:
    return DateTime(date=Date((255, 255, 255, 255)), time=Time((255, 255, 255, 255)))


def host_n_port(remote_address: Any) -> HostNPort:
    """The BACnetHostNPort of a peer from its socket address."""
    host, port = remote_address[0], remote_address[1]
    if ":" in host:
        return HostNPort(f"[{host}]:{port}")
    return HostNPort(f"{host}:{port}")


def parse_binding(binding: Optional[str]) -> Tuple[Optional[str], int]:
    """Interpret SC_Hub_Function_Binding or SC_Direct_Connect_Binding, a local
    matter (Clause 12.56): a port number, ":port", "host:port" or "[IPv6
    address]:port".  No host means every interface."""
    binding = (binding or "").strip()
    if not binding:
        raise ValueError("binding required")
    if binding.startswith("["):
        host, _, port = binding[1:].partition("]:")
    elif ":" in binding:
        host, _, port = binding.rpartition(":")
    else:
        host, port = "", binding
    return (host or None), int(port)


class HubConnectionState(enum.Enum):
    """Accepting peer states (Clause AB.6.2.3)."""

    IDLE = "idle"
    AWAITING_REQUEST = "awaiting-request"
    CONNECTED = "connected"
    DISCONNECTING = "disconnecting"


@bacpypes_debugging
class AcceptedConnection(BVLCPeer):
    """
    One accepted WebSocket connection, the accepting peer of a BACnet/SC
    connection (Clause AB.6.2.3).  The acceptor decides whether a
    Connect-Request is accepted, a subclass handles the messages of the
    CONNECTED state that are not about the connection itself.
    """

    _debug: Callable[..., None]
    _warning: Callable[..., None]
    _exception: Callable[..., None]

    acceptor: SCConnectionAcceptor
    ws: ServerConnection
    state: HubConnectionState

    # the connection peer node, known once its Connect-Request is accepted
    vmac: Optional[bytes]
    device_uuid: Optional[bytes]
    peer_address: HostNPort

    # the most recent error, None when the connection ended normally
    error: Optional[Tuple[int, int, str]]

    def __init__(self, acceptor: SCConnectionAcceptor, ws: ServerConnection) -> None:
        if _debug:
            AcceptedConnection._debug("__init__ %r", ws.remote_address)
        self.acceptor = acceptor
        self.ws = ws
        self.state = HubConnectionState.IDLE
        self.vmac = None
        self.device_uuid = None
        self.peer_address = host_n_port(ws.remote_address)
        self.error = None
        self._timers: Dict[str, Task] = {}
        self._closed = False

    def __repr__(self) -> str:
        vmac = self.vmac.hex() if self.vmac else "?"
        return f"<{self.__class__.__name__} {vmac} {self.state.value}>"

    def is_connected(self) -> bool:
        return self.state == HubConnectionState.CONNECTED

    #
    #   sending
    #

    async def _send(self, lpdu: LPDU) -> None:
        await self.send_raw(bytes(lpdu.encode().pduData))

    async def send_raw(self, data: bytes) -> None:
        """Send encoded octets, a connection that is going away is ignored."""
        try:
            await self.ws.send(data)
        except websockets.exceptions.ConnectionClosed:
            if _debug:
                AcceptedConnection._debug("    - connection closed, not sent")

    #
    #   timers
    #

    def _start_timer(self, name: str, delay: float, callback: Callable) -> None:
        self._cancel_timer(name)

        async def _fire() -> None:
            await asyncio.sleep(delay)
            await callback()

        self._timers[name] = asyncio.ensure_future(_fire())

    def _cancel_timer(self, name: str) -> None:
        task = self._timers.pop(name, None)
        if (task is not None) and (task is not asyncio.current_task()):
            task.cancel()

    def _cancel_all_timers(self) -> None:
        for name in list(self._timers):
            self._cancel_timer(name)

    #
    #   connection
    #

    async def run(self) -> None:
        """Run the connection until it ends (Clause AB.6.2.3)."""
        self.state = HubConnectionState.AWAITING_REQUEST
        self._start_timer(
            "connect_wait",
            self.acceptor.connect_wait_timeout,
            self._connect_wait_timeout,
        )
        try:
            async for message in self.ws:
                # only binary frames carry BVLC messages (Clause AB.7.5.3)
                if isinstance(message, str):
                    AcceptedConnection._warning("text frame received, closing")
                    self._set_error(ErrorCode.websocketDataNotAccepted, "text frame")
                    await self.ws.close(code=WEBSOCKET_CLOSE_DATA_NOT_ACCEPTED)
                    break
                await self.message(message)
                if self.state == HubConnectionState.IDLE:
                    break
        except asyncio.CancelledError:
            raise
        except websockets.exceptions.ConnectionClosed:
            pass
        except Exception as err:
            AcceptedConnection._exception("connection failed: %r", err)
            self._set_error(ErrorCode.websocketError, str(err))
        finally:
            # an unintended disconnection (Clause AB.6.2.3)
            if self.state != HubConnectionState.IDLE:
                rcvd = getattr(self.ws.protocol, "close_rcvd", None)
                code = rcvd.code if rcvd else None
                self._set_error(
                    websocket_close_error(code), f"WebSocket closed ({code})"
                )
            await self.close()

    def _set_error(self, error_code: int, details: str) -> None:
        if self.error is None:
            self.error = (ErrorClass.communication, error_code, details)

    async def close(self) -> None:
        """Close the WebSocket connection and enter the IDLE state."""
        if self._closed:
            return
        self._closed = True
        if _debug:
            AcceptedConnection._debug("close %r", self)
        self._cancel_all_timers()
        was_accepted = self.state in (
            HubConnectionState.CONNECTED,
            HubConnectionState.DISCONNECTING,
        )
        self.state = HubConnectionState.IDLE
        self.acceptor._connection_closed(self, was_accepted)
        try:
            await self.ws.close()
        except Exception:
            pass

    async def _connect_wait_timeout(self) -> None:
        AcceptedConnection._warning("no Connect-Request from %s", self.peer_address)
        self.acceptor._failed_request(self, ErrorCode.timeout, "no Connect-Request")
        await self.close()

    async def local_disconnect(self) -> None:
        """The 'Local disconnection' procedure (Clause AB.6.2.3)."""
        if _debug:
            AcceptedConnection._debug("local_disconnect %r", self)
        if self.state != HubConnectionState.CONNECTED:
            await self.close()
            return

        request = DisconnectRequest()
        request.bvlcMessageID = self.acceptor._next_message_id()
        self.state = HubConnectionState.DISCONNECTING
        self._cancel_timer("inactivity")
        self._cancel_timer("heartbeat_ack")
        self._start_timer(
            "disconnect_wait",
            self.acceptor.disconnect_wait_timeout,
            self._disconnect_wait_timeout,
        )
        await self._send(request)

    async def _disconnect_wait_timeout(self) -> None:
        self._set_error(ErrorCode.timeout, "no Disconnect-ACK")
        await self.close()

    #
    #   liveness (Clause AB.5.3.1)
    #

    def _restart_inactivity(self) -> None:
        if (
            self.state == HubConnectionState.CONNECTED
        ) and self.acceptor.inactivity_timeout:
            self._start_timer(
                "inactivity",
                self.acceptor.inactivity_timeout,
                self._inactivity_timeout,
            )

    async def _inactivity_timeout(self) -> None:
        """Nothing has been received for a while, test the connection with a
        Heartbeat-Request before it is terminated (Clause AB.5.3.1)."""
        if _debug:
            AcceptedConnection._debug("_inactivity_timeout %r", self)
        request = HeartbeatRequest()
        request.bvlcMessageID = self.acceptor._next_message_id()
        self._start_timer(
            "heartbeat_ack",
            self.acceptor.heartbeat_ack_timeout,
            self._heartbeat_ack_timeout,
        )
        await self._send(request)

    async def _heartbeat_ack_timeout(self) -> None:
        AcceptedConnection._warning("no Heartbeat-ACK from %r", self)
        self._set_error(ErrorCode.timeout, "no Heartbeat-ACK")
        await self.local_disconnect()

    #
    #   received messages
    #

    async def message(self, data: bytes) -> None:
        """A BVLC message was received from the connection peer."""
        # longer than this end accepts (Clause AB.7.5.3)
        if len(data) > self.acceptor.maximum_bvlc_length:
            AcceptedConnection._warning(
                "BVLC message of %d octets from %r discarded", len(data), self
            )
            return

        # without a Message ID there is nothing to answer (Clause AB.3.1.5)
        if len(data) < 4:
            AcceptedConnection._warning("BVLC message without a Message ID discarded")
            return

        self._restart_inactivity()
        header = RawHeader(data)

        # a subclass can deal with the message as it is, e.g. forwarding
        if (self.state == HubConnectionState.CONNECTED) and await self._connected_raw(
            header, data
        ):
            return

        decoded = await self._decode_message(data, header)
        if decoded is None:
            return
        lpdu, leftover = decoded
        if _debug:
            AcceptedConnection._debug("message %r %r", self, lpdu)
        if not await self._validate(lpdu, header, leftover):
            return

        if self.state == HubConnectionState.AWAITING_REQUEST:
            if isinstance(lpdu, ConnectRequest):
                await self.acceptor._connect_request(self, lpdu, header)
            elif _debug:
                AcceptedConnection._debug("    - not connected, dropped")
        elif self.state == HubConnectionState.CONNECTED:
            await self._connected_message(lpdu, header, data)
        elif self.state == HubConnectionState.DISCONNECTING:
            await self._disconnecting_message(lpdu)

    async def _connected_raw(self, header: RawHeader, data: bytes) -> bool:
        """Return True if a message received in the CONNECTED state has been
        dealt with before it is decoded."""
        return False

    async def _connected_message(
        self, lpdu: LPDU, header: RawHeader, data: bytes
    ) -> None:
        if isinstance(lpdu, HeartbeatRequest):
            ack = HeartbeatACK()
            ack.bvlcMessageID = lpdu.bvlcMessageID
            await self._send(ack)
        elif isinstance(lpdu, HeartbeatACK):
            self._cancel_timer("heartbeat_ack")
        elif isinstance(lpdu, DisconnectRequest):
            ack = DisconnectACK()
            ack.bvlcMessageID = lpdu.bvlcMessageID
            await self._send(ack)
            await self.close()
        elif isinstance(lpdu, ConnectRequest):
            AcceptedConnection._warning("Connect-Request from %r ignored", self)
        else:
            await self._connected_other(lpdu, header, data)

    async def _connected_other(
        self, lpdu: LPDU, header: RawHeader, data: bytes
    ) -> None:
        """Any other message in the CONNECTED state."""
        if _debug:
            AcceptedConnection._debug("    - ignored")

    async def _disconnecting_message(self, lpdu: LPDU) -> None:
        if isinstance(lpdu, DisconnectACK) or (
            isinstance(lpdu, Result)
            and (lpdu.result_function == LPCI.disconnectRequest)
        ):
            await self.close()
        elif isinstance(lpdu, HeartbeatRequest):
            ack = HeartbeatACK()
            ack.bvlcMessageID = lpdu.bvlcMessageID
            await self._send(ack)


@bacpypes_debugging
class HubConnection(AcceptedConnection):
    """
    One hub connection accepted by the hub function.
    """

    _debug: Callable[..., None]

    @property
    def hub(self) -> SCHubFunction:
        return self.acceptor  # type: ignore[return-value]

    async def _connected_raw(self, header: RawHeader, data: bytes) -> bool:
        # messages with a destination are for other nodes (Clause AB.5.3)
        if header.control_flags & DESTINATION_VMAC_FLAG:
            await self.hub._forward(self, header, data)
            return True
        return False

    async def _connected_other(
        self, lpdu: LPDU, header: RawHeader, data: bytes
    ) -> None:
        if isinstance(lpdu, EncapsulatedNPDU):
            # the hub function has no network entity
            if _debug:
                HubConnection._debug("    - NPDU for the hub function dropped")
        elif isinstance(
            lpdu, (AddressResolution, AdvertisementSolicitation, ProprietaryMessage)
        ):
            await self._nak(header, ErrorCode.optionalFunctionalityNotSupported)
        elif _debug:
            HubConnection._debug("    - ignored")


@bacpypes_debugging
class SCConnectionAcceptor:
    """
    The accepting side of BACnet/SC connections: a secure WebSocket server for
    one subprotocol on a binding, and the accepting peer rules for
    Connect-Request messages (Clause AB.6.2.3).  The Connect-Accept carries the
    VMAC of the local node and the Device UUID of the device.  A subclass
    keeps the connection status.
    """

    _debug: Callable[..., None]
    _warning: Callable[..., None]
    _info: Callable[..., None]
    _exception: Callable[..., None]

    # the only subprotocol accepted (Clause AB.7.1)
    subprotocol: str = HUB_SUBPROTOCOL

    # the class of the accepted connections
    connection_class: type = AcceptedConnection

    def __init__(
        self,
        ssl_context: Any,
        binding: str,
        device_uuid: uuid.UUID,
        local_vmac: Callable[[], SecureConnectAddress],
        *,
        maximum_bvlc_length: int = 1497,
        maximum_npdu_length: int = 1476,
        connect_wait_timeout: float = 10.0,
        disconnect_wait_timeout: float = 10.0,
        inactivity_timeout: Optional[float] = 600.0,
        heartbeat_ack_timeout: float = 10.0,
        failed_requests_size: int = 16,
        on_status_change: Optional[Callable[[List[Any], List[Any]], None]] = None,
    ) -> None:
        if _debug:
            SCConnectionAcceptor._debug("__init__ %r %r", binding, device_uuid)
        if ssl_context is None:
            raise ValueError("BACnet/SC requires an SSL context with credentials")

        self.ssl_context = ssl_context
        self.host, self.port = parse_binding(binding)
        self.device_uuid = device_uuid
        self.local_vmac = local_vmac

        self.maximum_bvlc_length = maximum_bvlc_length
        self.maximum_npdu_length = maximum_npdu_length
        self.connect_wait_timeout = connect_wait_timeout
        self.disconnect_wait_timeout = disconnect_wait_timeout
        self.inactivity_timeout = inactivity_timeout
        self.heartbeat_ack_timeout = heartbeat_ack_timeout
        self.failed_requests_size = failed_requests_size
        self.on_status_change = on_status_change

        self._message_id = int.from_bytes(uuid.uuid4().bytes[:2], "big")
        self._server: Optional[Server] = None
        self.listening = asyncio.Event()

        # every WebSocket connection, and the CONNECTED ones by node
        self.connections: List[AcceptedConnection] = []
        self.by_vmac: Dict[bytes, AcceptedConnection] = {}
        self.by_uuid: Dict[bytes, AcceptedConnection] = {}

        # for the SC_Failed_Connection_Requests property
        self.failed_requests: List[SCFailedConnectionRequest] = []

    def _next_message_id(self) -> int:
        message_id = self._message_id
        self._message_id = (self._message_id + 1) & 0xFFFF
        return message_id

    #
    #   server
    #

    async def start(
        self,
        *,
        retry_interval: Optional[float] = None,
        retry_count: Optional[int] = None,
    ) -> None:
        """Start accepting connections.

        Binding the listening socket is retried like the IPv4 and IPv6
        datagram sockets, sometimes during boot the interface isn't ready or
        the port is still in use by another process.  The first failure is
        reported on stderr, after `retry_count` failed attempts (if it is not
        zero) the OSError is raised, a `retry_count` of zero means keep trying
        forever.  The defaults are the `endpoint_retry_interval` and
        `endpoint_retry_count` settings.
        """
        if _debug:
            SCConnectionAcceptor._debug("start %r %r", self.host, self.port)
        if retry_interval is None:
            retry_interval = settings.endpoint_retry_interval
        if retry_count is None:
            retry_count = settings.endpoint_retry_count
        where = f"[{self.host}]" if self.host and ":" in self.host else self.host
        where = f"{where or '*'}:{self.port}"

        attempt = 0
        while True:
            try:
                self._server = await serve(
                    self._accept,
                    self.host,
                    self.port,
                    ssl=self.ssl_context,
                    select_subprotocol=self._select_subprotocol,
                    # BVLC messages as they are, the BACnet heartbeat is the
                    # keep-alive (Clauses AB.6.3, AB.7.1, AB.7.3)
                    ping_interval=None,
                    compression=None,
                    max_size=max(self.maximum_bvlc_length, WEBSOCKET_MAX_MESSAGE_SIZE),
                )
                break
            except OSError as err:
                attempt += 1
                if _debug:
                    SCConnectionAcceptor._debug(
                        "    - could not listen on %s (%d): %r", where, attempt, err
                    )
                if retry_count and (attempt >= retry_count):
                    sys.stderr.write(
                        f"bacpypes3: cannot listen on {where}: {err},"
                        f" giving up after {attempt} attempt(s)\n"
                    )
                    raise
                if attempt == 1:
                    sys.stderr.write(
                        f"bacpypes3: cannot listen on {where}: {err},"
                        f" retrying every {retry_interval}s\n"
                    )
                await asyncio.sleep(retry_interval)

        self.listening.set()

    def _select_subprotocol(
        self, connection: ServerConnection, subprotocols: Any
    ) -> Any:
        """Only the one subprotocol is accepted (Clauses AB.4, AB.5.3.1)."""
        if self.subprotocol in subprotocols:
            return websockets.Subprotocol(self.subprotocol)
        raise websockets.exceptions.NegotiationError(
            f"the {self.subprotocol!r} subprotocol is required"
        )

    async def _accept(self, ws: ServerConnection) -> None:
        """A WebSocket connection was accepted."""
        if _debug:
            SCConnectionAcceptor._debug("_accept %r", ws.remote_address)
        connection = self.connection_class(self, ws)

        # the peer certificate must be directly signed by a configured issuer
        # (Clause AB.7.4 (d))
        try:
            check_directly_signed(
                ws.transport.get_extra_info("ssl_object"), self.ssl_context
            )
        except Exception as err:
            SCConnectionAcceptor._warning(
                "%s rejected: %s", connection.peer_address, err
            )
            self._failed_request(
                connection, ErrorCode.tlsClientAuthenticationFailed, str(err)
            )
            await ws.close(code=WEBSOCKET_CLOSE_POLICY_VIOLATION)
            return

        self.connections.append(connection)
        try:
            await connection.run()
        finally:
            if connection in self.connections:
                self.connections.remove(connection)

    async def close(self) -> None:
        """Disconnect the peers and stop accepting connections."""
        if _debug:
            SCConnectionAcceptor._debug("close")
        connections = list(self.connections)
        for connection in connections:
            await connection.local_disconnect()

        # give the peers a chance to answer the Disconnect-Request
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.disconnect_wait_timeout
        while any(c.state != HubConnectionState.IDLE for c in connections):
            if loop.time() > deadline:
                break
            await asyncio.sleep(0.01)
        for connection in connections:
            if connection.state != HubConnectionState.IDLE:
                await connection.close()

        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        self.listening.clear()

    #
    #   connection establishment (Clause AB.6.2.3)
    #

    def _existing_connection(self, device_uuid: bytes) -> Any:
        """The existing connection to the device with this Device UUID."""
        return self.by_uuid.get(device_uuid)

    def _vmac_collision(self, vmac: bytes, device_uuid: bytes) -> Optional[str]:
        """Describe the peer already using this VMAC, None if no peer does."""
        other = self.by_vmac.get(vmac)
        if other is None:
            return None
        return str(uuid.UUID(bytes=other.device_uuid or bytes(16)))

    async def _replace_connection(self, existing: Any) -> None:
        """Disconnect the existing connection of a device that connected
        again."""
        if isinstance(existing, AcceptedConnection):
            self._unregister(existing)
        asyncio.ensure_future(existing.local_disconnect())

    async def _connect_request(
        self, connection: AcceptedConnection, lpdu: ConnectRequest, header: RawHeader
    ) -> None:
        vmac = bytes(lpdu.vmac_address.addrAddr)
        device_uuid = lpdu.device_uuid.bytes
        if _debug:
            SCConnectionAcceptor._debug(
                "_connect_request %s %s", vmac.hex(), lpdu.device_uuid
            )
        connection.vmac = vmac
        connection.device_uuid = device_uuid

        # not a VMAC a device can have (Clause H.7.3)
        if not SecureConnectAddress.is_device_vmac(vmac):
            await self._reject_request(
                connection, lpdu, ErrorCode.parameterOutOfRange, "invalid VMAC"
            )
            return

        # a known Device UUID replaces the existing connection; a VMAC in use
        # by another device is a collision (Clauses AB.6.2.1, AB.6.2.3)
        existing = self._existing_connection(device_uuid)
        if existing is None:
            other = self._vmac_collision(vmac, device_uuid)
            if other is not None:
                SCConnectionAcceptor._warning(
                    "VMAC %s of %s already in use by %s",
                    vmac.hex(),
                    lpdu.device_uuid,
                    other,
                )
                await self._reject_request(
                    connection, lpdu, ErrorCode.nodeDuplicateVmac, "duplicate VMAC"
                )
                return
        else:
            SCConnectionAcceptor._warning(
                "%s connected again, closing the previous connection",
                lpdu.device_uuid,
            )
            await self._replace_connection(existing)

        # accepted
        connection._cancel_timer("connect_wait")
        connection.state = HubConnectionState.CONNECTED
        self.by_vmac[vmac] = connection
        self.by_uuid[device_uuid] = connection

        # the VMAC of the local node and the Device UUID of the device
        # (Clauses AB.2.11, AB.5.3.1), with the capabilities (AB.2.3.1.2)
        accept = ConnectAccept(
            vmac_address=VirtualAddress(self.local_vmac().addrAddr),
            device_uuid=self.device_uuid,
            maximum_bvlc_length=self.maximum_bvlc_length,
            maximum_npdu_length=self.maximum_npdu_length,
        )
        accept.bvlcMessageID = lpdu.bvlcMessageID
        accept.bvlcDestinationOptions = [HelloHeaderOption(capabilities=0)]
        await connection._send(accept)
        connection._restart_inactivity()

        SCConnectionAcceptor._info("%s connected as %s", lpdu.device_uuid, vmac.hex())
        self._connection_accepted(connection)

    def _connection_accepted(self, connection: AcceptedConnection) -> None:
        """A Connect-Request was accepted."""

    async def _reject_request(
        self,
        connection: AcceptedConnection,
        lpdu: ConnectRequest,
        error_code: int,
        details: str,
    ) -> None:
        """NAK a Connect-Request, close the connection (Clause AB.6.2.3)."""
        nak = Result(
            result_function=LPCI.connectRequest,
            result_code=0x01,
            error_class=ErrorClass.communication,
            error_code=error_code,
        )
        nak.bvlcMessageID = lpdu.bvlcMessageID
        await connection._send(nak)
        self._failed_request(connection, error_code, details)
        await connection.close()

    def _unregister(self, connection: AcceptedConnection) -> None:
        if connection.vmac and (self.by_vmac.get(connection.vmac) is connection):
            del self.by_vmac[connection.vmac]
        if connection.device_uuid and (
            self.by_uuid.get(connection.device_uuid) is connection
        ):
            del self.by_uuid[connection.device_uuid]

    def _connection_closed(
        self, connection: AcceptedConnection, was_accepted: bool
    ) -> None:
        """A connection entered the IDLE state."""
        self._unregister(connection)

    def _failed_request(
        self, connection: AcceptedConnection, error_code: int, details: str
    ) -> None:
        """Record a failed connection request, one entry per peer IP address
        and the oldest is replaced when the list is full (Clause 12.56)."""
        entry = SCFailedConnectionRequest(
            timestamp=DateTime.now(),
            peerAddress=connection.peer_address,
            error=ErrorType(errorClass=ErrorClass.communication, errorCode=error_code),
            errorDetails=details,
        )
        if connection.vmac is not None:
            entry.peerVMAC = connection.vmac
        if connection.device_uuid is not None:
            entry.peerUUID = connection.device_uuid

        host = connection.peer_address.host
        for i, existing in enumerate(self.failed_requests):
            if existing.peerAddress.host == host:
                del self.failed_requests[i]
                break
        else:
            if len(self.failed_requests) >= self.failed_requests_size:
                del self.failed_requests[0]
        self.failed_requests.append(entry)
        self._status_changed()

    def _status(self) -> List[Any]:
        """The connection status entries, for the Network Port."""
        return []

    def _status_changed(self) -> None:
        if self.on_status_change is not None:
            try:
                self.on_status_change(self._status(), list(self.failed_requests))
            except Exception as err:
                SCConnectionAcceptor._exception(
                    "status change callback failed: %r", err
                )


@bacpypes_debugging
class SCHubFunction(SCConnectionAcceptor):
    """
    BACnet/SC hub function (Clauses AB.5.1 and AB.5.3).

    Accepts secure WebSocket connections using the hub subprotocol on the
    binding, keeps a table of the connected nodes by VMAC and Device UUID, and
    forwards BVLC messages between them without changing the Message ID or
    any header options.  The status of the connections is passed to
    on_status_change, for the SC_Hub_Function_Connection_Status and
    SC_Failed_Connection_Requests properties of the Network Port.
    """

    _debug: Callable[..., None]
    _info: Callable[..., None]

    subprotocol = HUB_SUBPROTOCOL
    connection_class = HubConnection

    def __init__(
        self,
        ssl_context: Any,
        binding: str,
        device_uuid: uuid.UUID,
        local_vmac: Callable[[], SecureConnectAddress],
        *,
        maximum_bvlc_length: int = HUB_MINIMUM_BVLC_LENGTH,
        maximum_npdu_length: int = HUB_MINIMUM_NPDU_LENGTH,
        on_status_change: Optional[
            Callable[
                [List[SCHubFunctionConnection], List[SCFailedConnectionRequest]], None
            ]
        ] = None,
        **kwargs: Any,
    ) -> None:
        if _debug:
            SCHubFunction._debug("__init__ %r %r", binding, device_uuid)
        # the hub forwards at least the minimum sizes (Clause AB.5.1)
        super().__init__(
            ssl_context,
            binding,
            device_uuid,
            local_vmac,
            maximum_bvlc_length=max(maximum_bvlc_length, HUB_MINIMUM_BVLC_LENGTH),
            maximum_npdu_length=max(maximum_npdu_length, HUB_MINIMUM_NPDU_LENGTH),
            on_status_change=on_status_change,
            **kwargs,
        )

        # status for the Network Port properties, by Device UUID
        self.connection_status: Dict[bytes, SCHubFunctionConnection] = {}

    def _connection_accepted(self, connection: AcceptedConnection) -> None:
        assert connection.device_uuid is not None
        self.connection_status[connection.device_uuid] = SCHubFunctionConnection(
            connectionState=SCConnectionState.connected,
            connectTimestamp=DateTime.now(),
            disconnectTimestamp=unspecified_datetime(),
            peerAddress=connection.peer_address,
            peerVMAC=connection.vmac,
            peerUUID=connection.device_uuid,
        )
        self._status_changed()

    def _connection_closed(
        self, connection: AcceptedConnection, was_accepted: bool
    ) -> None:
        """A connection entered the IDLE state."""
        replaced = (connection.device_uuid is not None) and (
            self.by_uuid.get(connection.device_uuid) not in (None, connection)
        )
        self._unregister(connection)
        if (not was_accepted) or replaced or (connection.device_uuid is None):
            return

        status = self.connection_status.get(connection.device_uuid)
        if status is None:
            return
        status.disconnectTimestamp = DateTime.now()
        if connection.error is None:
            status.connectionState = SCConnectionState.notConnected
        else:
            error_class, error_code, details = connection.error
            status.connectionState = SCConnectionState.disconnectedWithErrors
            status.error = ErrorType(errorClass=error_class, errorCode=error_code)
            status.errorDetails = details
        SCHubFunction._info("%s disconnected", uuid.UUID(bytes=connection.device_uuid))
        self._status_changed()

    def _status(self) -> List[Any]:
        return list(self.connection_status.values())

    #
    #   forwarding (Clauses AB.5.3.2 and AB.5.3.3)
    #

    async def _forward(
        self, source: AcceptedConnection, header: RawHeader, data: bytes
    ) -> None:
        """Forward a message with a 'Destination Virtual Address'.  The
        'Originating Virtual Address' becomes the VMAC of the source node, a
        unicast loses its destination, and the Message ID, header options and
        payload are not changed (Clause AB.3.1.3)."""
        if header.destination is None:
            await source._reject(
                header, ErrorCode.messageIncomplete, "destination VMAC cut off"
            )
            return
        assert source.vmac is not None

        flags = header.control_flags | ORIGINATING_VMAC_FLAG
        rest = bytes(data[header.rest_offset :])
        if header.is_broadcast:
            message = (
                bytes((data[0], flags))
                + bytes(data[2:4])
                + source.vmac
                + header.destination
                + rest
            )
            targets = [
                connection
                for connection in self.by_vmac.values()
                if connection is not source
            ]
            if _debug:
                SCHubFunction._debug(
                    "    - broadcast from %s to %d", source.vmac.hex(), len(targets)
                )
            await asyncio.gather(
                *(target.send_raw(message) for target in targets),
                return_exceptions=True,
            )
        else:
            target = self.by_vmac.get(header.destination)
            if (target is None) or (target is source):
                if _debug:
                    SCHubFunction._debug(
                        "    - no connection for %s, discarded",
                        header.destination.hex(),
                    )
                return
            if _debug:
                SCHubFunction._debug(
                    "    - unicast from %s to %s",
                    source.vmac.hex(),
                    header.destination.hex(),
                )
            message = (
                bytes((data[0], flags & ~DESTINATION_VMAC_FLAG))
                + bytes(data[2:4])
                + source.vmac
                + rest
            )
            await target.send_raw(message)
