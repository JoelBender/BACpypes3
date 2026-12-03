#!/usr/bin/python

"""
BACnet/SC Node Switch and Direct Connections

The node switch is the peer of the direct connections of a node (Clause
AB.4).  It sits between the BVLL entity's codec and the hub connector: a
unicast BVLC message for a node with a direct connection goes through that
connection, everything else goes to the hub connector, and messages received
on a direct connection go up to the BVLL entity as if they came from the hub,
with the connection peer as the originating node.

Direct connections are optional.  A node can initiate them (DirectConnector,
the initiating peer of Clause AB.6.2.2), accept them (SCDirectConnectAcceptor
and DirectConnection, the accepting peer of Clause AB.6.2.3), or both.  When
to initiate a direct connection is a local matter (Clause AB.4): call
SCNodeSwitch.connect() with the VMAC of the other node, which uses the
configured URIs for that node or asks it for them with an Address-Resolution
message through the hub (Clause AB.4.1).
"""

from __future__ import annotations

import asyncio
import copy
import ssl
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

import websockets

from ..basetypes import (
    DateTime,
    ErrorClass,
    ErrorCode,
    ErrorType,
    SCConnectionState,
    SCDirectConnection,
)
from ..comm import Client, Server
from ..debugging import ModuleLogger, bacpypes_debugging
from ..pdu import PDU, SecureConnectAddress
from .bvll import (
    LPDU,
    AddressResolution,
    AddressResolutionACK,
    Advertisement,
    AdvertisementSolicitation,
    ConnectAccept,
    DisconnectACK,
    DisconnectRequest,
    EncapsulatedNPDU,
    Result,
)
from .hub import (
    DESTINATION_VMAC_FLAG,
    ORIGINATING_VMAC_FLAG,
    AcceptedConnection,
    HubConnectionState,
    SCConnectionAcceptor,
    host_n_port,
    unspecified_datetime,
)
from .service import (
    DIRECT_CONNECT_SUBPROTOCOL,
    HubConnectorState,
    RawHeader,
    SCHubConnector,
    websocket_close_error,
)

# some debugging
_debug = 0
_log = ModuleLogger(globals())


def without_vmacs(header: RawHeader) -> RawHeader:
    """The header of a message received on a direct connection, for its NAK.
    The NAK goes back on the same connection without VMACs, whatever the
    message claimed (Clause AB.4.2.2)."""
    header = copy.copy(header)
    header.origin = None
    header.addressable = True
    return header


def connect_error_code(err: BaseException) -> int:
    """The error code for a failure to establish a WebSocket connection."""
    if isinstance(err, ssl.SSLCertVerificationError):
        return ErrorCode.tlsServerAuthenticationFailed
    if isinstance(err, ssl.SSLError):
        return ErrorCode.tlsError
    if isinstance(err, ConnectionRefusedError):
        return ErrorCode.tcpConnectionRefused
    if isinstance(err, (asyncio.TimeoutError, TimeoutError)):
        return ErrorCode.tcpConnectTimeout
    if isinstance(err, websockets.exceptions.InvalidHandshake):
        return ErrorCode.websocketError
    if isinstance(err, OSError):
        return ErrorCode.tcpError
    return ErrorCode.websocketError


@bacpypes_debugging
class DirectConnector(SCHubConnector):
    """
    A direct connection initiated to the node switch of another node, the
    initiating peer of a BACnet/SC connection (Clause AB.6.2.2).  It uses
    the hub connector's VMAC, Device UUID, credentials and timeouts, and makes
    one connection attempt, the node switch decides when to try again.
    """

    _debug: Callable[..., None]
    _warning: Callable[..., None]

    subprotocol = DIRECT_CONNECT_SUBPROTOCOL

    def __init__(self, switch: SCNodeSwitch, uri: str) -> None:
        if _debug:
            DirectConnector._debug("__init__ %r", uri)
        hub_connector = switch.hub_connector
        super().__init__(
            switch.local_vmac(),
            hub_connector.device_uuid,
            uri,
            ssl_context=switch.ssl_context,
            maximum_bvlc_length=hub_connector.maximum_bvlc_length,
            maximum_npdu_length=hub_connector.maximum_npdu_length,
            connect_wait_timeout=hub_connector.connect_wait_timeout,
            heartbeat_timeout=hub_connector.heartbeat_timeout,
            disconnect_wait_timeout=hub_connector.disconnect_wait_timeout,
            minimum_reconnect_time=hub_connector.minimum_reconnect_time,
            maximum_reconnect_time=hub_connector.maximum_reconnect_time,
        )
        self.switch = switch
        self.uri = uri

        # one sequence of Message IDs for the node (Clause AB.3.1.3)
        self._next_message_id = hub_connector._next_message_id  # type: ignore[method-assign]

        # the accepting peer, learned from the WebSocket connection and the
        # Connect-Accept
        self.peer_address: Any = None

        # how the connection ended: None when it ended normally, otherwise
        # the error class, error code and details
        self.error: Optional[Tuple[int, int, str]] = None
        self._clean = False

        # closed because there is already a direct connection to the node
        self.duplicate = False

        # set when the connection attempt is over and the connection closed
        self.finished = asyncio.Event()

    def __repr__(self) -> str:
        vmac = self.peer_vmac.addrAddr.hex() if self.peer_vmac else "?"
        return f"<DirectConnector {vmac} {self.uri} {self._state.value}>"

    def is_connected(self) -> bool:
        return self._state == HubConnectorState.CONNECTED

    def _set_error(self, error_code: int, details: str) -> None:
        if self.error is None:
            self.error = (ErrorClass.communication, error_code, details)

    #
    #   sending
    #

    async def send_raw(self, data: bytes) -> None:
        """Send encoded octets, a connection that is going away is ignored."""
        conn = self._conn
        if (conn is None) or (self._state != HubConnectorState.CONNECTED):
            return
        try:
            await conn.send(data)
        except websockets.exceptions.ConnectionClosed:
            if _debug:
                DirectConnector._debug("    - connection closed, not sent")

    #
    #   received messages
    #

    async def _accept_destination(self, header: RawHeader, lpdu: LPDU) -> bool:
        """A broadcast from a direct connection is discarded, a message that
        names its originating node is rejected, the peer is the only node it
        can come from, and a unicast has to be for this node (Clause
        AB.4.2.2)."""
        if header.is_broadcast is not False:
            if _debug:
                DirectConnector._debug("    - broadcast discarded")
            return False
        if lpdu.bvlcOriginatingVirtualAddress is not None:
            await self._reject(
                without_vmacs(header),
                ErrorCode.parameterOutOfRange,
                "originating VMAC on a direct connection",
            )
            return False
        destination = lpdu.bvlcDestinationVirtualAddress
        if (destination is not None) and (
            destination.addrAddr != self.switch.local_vmac().addrAddr
        ):
            if _debug:
                DirectConnector._debug("    - not for this node, discarded")
            return False
        return True

    async def _deliver_npdu(self, data: bytes) -> None:
        assert self.peer_vmac is not None
        await self.switch._deliver(self.peer_vmac.addrAddr, data)

    def _accept_uris(self) -> Optional[List[str]]:
        return self.switch._accept_uris()

    def _hub_connection_status(self) -> int:
        return self.switch.hub_connector._hub_connection_status()

    async def _handle_connect_accept(self, lpdu: ConnectAccept) -> None:
        if self._state != HubConnectorState.AWAITING_ACCEPT:
            return
        await super()._handle_connect_accept(lpdu)
        self.switch._initiated_connected(self)

    async def _handle_result(self, lpdu: Result) -> None:
        """A NAK of the Connect-Request ends the attempt.  A duplicate VMAC
        means this node chooses a new VMAC (Clause AB.6.2.2), which the hub
        connector does, because the VMAC belongs to the node."""
        if (
            (self._state == HubConnectorState.AWAITING_ACCEPT)
            and (lpdu.result_code == 0x01)
            and (lpdu.bvlcOriginatingVirtualAddress is None)
        ):
            DirectConnector._warning(
                "Connect-Request to %s rejected: %s",
                self.uri,
                ErrorCode(lpdu.error_code),
            )
            self._set_error(lpdu.error_code, "Connect-Request rejected")
            if lpdu.error_code == ErrorCode.nodeDuplicateVmac:
                asyncio.ensure_future(self.switch.hub_connector.vmac_collision())
            await self._close_connection()
            return
        await super()._handle_result(lpdu)

    async def _handle_disconnect_request(self, lpdu: DisconnectRequest) -> None:
        self._clean = True
        await super()._handle_disconnect_request(lpdu)

    async def _handle_disconnect_ack(self, lpdu: DisconnectACK) -> None:
        self._clean = True
        await super()._handle_disconnect_ack(lpdu)

    async def _fsm_connect_wait_timeout(self) -> None:
        self._set_error(ErrorCode.timeout, "no Connect-Accept")
        await super()._fsm_connect_wait_timeout()

    async def _fsm_heartbeat_ack_timeout(self) -> None:
        self._set_error(ErrorCode.timeout, "no Heartbeat-ACK")
        await super()._fsm_heartbeat_ack_timeout()

    #
    #   connection
    #

    async def run(self) -> None:
        """Make one attempt at the direct connection and run it until it
        ends."""
        if _debug:
            DirectConnector._debug("run %r", self.uri)
        try:
            self._state = HubConnectorState.AWAITING_WEBSOCKET
            try:
                conn = await self._connect(self.uri)
            except asyncio.CancelledError:
                raise
            except Exception as err:
                DirectConnector._warning(
                    "direct connection to %s failed: %r", self.uri, err
                )
                self._state = HubConnectorState.IDLE
                self._set_error(connect_error_code(err), str(err))
                return

            self.peer_address = host_n_port(conn.remote_address)
            await self._session(conn)

            # an unintended disconnection (Clause AB.6.2.2)
            if not self._clean:
                code = getattr(conn, "close_code", None)
                self._set_error(
                    websocket_close_error(code), f"WebSocket closed ({code})"
                )
        finally:
            self.finished.set()
            self.switch._initiated_closed(self)

    async def local_disconnect(self) -> None:
        """The 'Local disconnection' procedure (Clause AB.6.2.2)."""
        if _debug:
            DirectConnector._debug("local_disconnect %r", self)
        self._closing = True
        if self._state == HubConnectorState.CONNECTED:
            await self._disconnect()
        else:
            await self._close_connection()


@bacpypes_debugging
class DirectConnection(AcceptedConnection):
    """
    A direct connection accepted by the node switch, the accepting peer of a
    BACnet/SC connection (Clause AB.6.2.3).
    """

    _debug: Callable[..., None]
    _warning: Callable[..., None]

    @property
    def switch(self) -> SCNodeSwitch:
        return self.acceptor.switch  # type: ignore[attr-defined]

    async def _connected_raw(self, header: RawHeader, data: bytes) -> bool:
        """A broadcast from a direct connection is discarded, a message that
        names its originating node is rejected, the peer is the only node it
        can come from, and a unicast has to be for this node (Clause
        AB.4.2.2)."""
        if header.is_broadcast is not False:
            if _debug:
                DirectConnection._debug("    - broadcast discarded")
            return True
        if header.control_flags & ORIGINATING_VMAC_FLAG:
            await self._reject(
                without_vmacs(header),
                ErrorCode.parameterOutOfRange,
                "originating VMAC on a direct connection",
            )
            return True
        if (header.destination is not None) and (
            header.destination != self.switch.local_vmac().addrAddr
        ):
            if _debug:
                DirectConnection._debug("    - not for this node, discarded")
            return True
        return False

    async def _connected_other(
        self, lpdu: LPDU, header: RawHeader, data: bytes
    ) -> None:
        if isinstance(lpdu, EncapsulatedNPDU):
            assert self.vmac is not None
            await self.switch._deliver(self.vmac, data)

        elif isinstance(lpdu, AddressResolution):
            # the same answer as through the hub (Clause AB.3.3)
            uris = self.switch._accept_uris()
            if uris is None:
                await self._nak(header, ErrorCode.optionalFunctionalityNotSupported)
                return
            ack = AddressResolutionACK(" ".join(uris))
            ack.bvlcMessageID = lpdu.bvlcMessageID
            await self._send(ack)

        elif isinstance(lpdu, AdvertisementSolicitation):
            # not a response, so it has its own Message ID (Clause AB.3.2)
            hub_connector = self.switch.hub_connector
            advertisement = Advertisement(
                hub_connection_status=hub_connector._hub_connection_status(),
                accept_direct_connections=int(self.switch._accept_uris() is not None),
                maximum_bvlc_length=self.acceptor.maximum_bvlc_length,
                maximum_npdu_length=self.acceptor.maximum_npdu_length,
            )
            advertisement.bvlcMessageID = self.acceptor._next_message_id()
            await self._send(advertisement)

        elif isinstance(lpdu, Result):
            if lpdu.result_code:
                DirectConnection._warning(
                    "BVLC-Result NAK for message %d (function %d) from %r: %s %s",
                    lpdu.bvlcMessageID,
                    lpdu.result_function,
                    self,
                    ErrorCode(lpdu.error_code),
                    lpdu.error_details,
                )

        elif _debug:
            DirectConnection._debug("    - ignored: %r", lpdu)


@bacpypes_debugging
class SCDirectConnectAcceptor(SCConnectionAcceptor):
    """
    Accepts direct connections for the node switch on SC_Direct_Connect_Binding.
    The local BVLL entity counts as a connection peer, so a Connect-Request
    with this node's VMAC is a collision, and a node that already has a
    direct connection, initiated or accepted, replaces it (Clauses AB.6.2.1
    and AB.6.2.3).
    """

    _debug: Callable[..., None]

    subprotocol = DIRECT_CONNECT_SUBPROTOCOL
    connection_class = DirectConnection

    def __init__(
        self, switch: SCNodeSwitch, ssl_context: Any, binding: str, **kwargs: Any
    ) -> None:
        hub_connector = switch.hub_connector
        super().__init__(
            ssl_context,
            binding,
            hub_connector.device_uuid,
            switch.local_vmac,
            maximum_bvlc_length=hub_connector.maximum_bvlc_length,
            maximum_npdu_length=hub_connector.maximum_npdu_length,
            connect_wait_timeout=hub_connector.connect_wait_timeout,
            disconnect_wait_timeout=hub_connector.disconnect_wait_timeout,
            **kwargs,
        )
        self.switch = switch

    def _existing_connection(self, device_uuid: bytes) -> Any:
        return self.switch.by_uuid.get(device_uuid)

    def _vmac_collision(self, vmac: bytes, device_uuid: bytes) -> Optional[str]:
        if vmac == self.switch.local_vmac().addrAddr:
            return "this node"
        other = self.switch.by_vmac.get(vmac)
        if other is None:
            return None
        return str(uuid.UUID(bytes=_peer_uuid(other) or bytes(16)))

    async def _replace_connection(self, existing: Any) -> None:
        self.switch._unregister(existing)
        await super()._replace_connection(existing)

    def _connection_accepted(self, connection: AcceptedConnection) -> None:
        self.switch._accepted_connected(connection)

    def _connection_closed(
        self, connection: AcceptedConnection, was_accepted: bool
    ) -> None:
        super()._connection_closed(connection, was_accepted)
        self.switch._accepted_closed(connection, was_accepted)

    def _status_changed(self) -> None:
        self.switch._status_changed()


Peer = Union[DirectConnector, DirectConnection]


def _peer_vmac(peer: Peer) -> Optional[bytes]:
    if isinstance(peer, DirectConnector):
        return peer.peer_vmac.addrAddr if peer.peer_vmac else None
    return peer.vmac


def _peer_uuid(peer: Peer) -> Optional[bytes]:
    if isinstance(peer, DirectConnector):
        return peer.peer_uuid.bytes if peer.peer_uuid else None
    return peer.device_uuid


@bacpypes_debugging
class SCNodeSwitch(Client[PDU], Server[PDU]):
    """
    BACnet/SC node switch (Clause AB.4.2), bound between the BVLL entity's
    codec (above) and the hub connector (below).  The accept URIs can be
    changed while it runs, they are what Address-Resolution-ACK messages
    return.

    The status of the direct connections is passed to on_status_change for
    the SC_Direct_Connect_Connection_Status and SC_Failed_Connection_Requests
    properties of the Network Port.
    """

    _debug: Callable[..., None]
    _warning: Callable[..., None]
    _info: Callable[..., None]
    _exception: Callable[..., None]

    def __init__(
        self,
        hub_connector: SCHubConnector,
        local_vmac: Callable[[], SecureConnectAddress],
        *,
        ssl_context: Any,
        initiate: bool = False,
        accept: bool = False,
        server_ssl_context: Any = None,
        binding: Optional[str] = None,
        accept_uris: Optional[List[str]] = None,
        direct_connect_uris: Optional[Dict[bytes, List[str]]] = None,
        inactivity_timeout: Optional[float] = 600.0,
        failed_requests_size: int = 16,
        on_status_change: Optional[
            Callable[[List[SCDirectConnection], List[Any]], None]
        ] = None,
        cid: Optional[str] = None,
        sid: Optional[str] = None,
    ) -> None:
        if _debug:
            SCNodeSwitch._debug(
                "__init__ initiate=%r accept=%r binding=%r", initiate, accept, binding
            )
        Client.__init__(self, cid)
        Server.__init__(self, sid)

        self.hub_connector = hub_connector
        self.local_vmac = local_vmac
        self.ssl_context = ssl_context
        self.initiate_enabled = initiate
        self.accept_enabled = accept
        self.accept_uris = list(accept_uris or [])
        self.on_status_change = on_status_change

        # statically configured URIs by VMAC, these take precedence over the
        # URIs in an Address-Resolution-ACK (Clause AB.1.5.1)
        self.direct_connect_uris = dict(direct_connect_uris or {})

        # the connected peers, one direct connection per node (Clause AB.1.6)
        self.by_vmac: Dict[bytes, Peer] = {}
        self.by_uuid: Dict[bytes, Peer] = {}

        # every initiated connection that is still running
        self.initiated: List[DirectConnector] = []

        # when a connection to an accepting peer was last attempted, for the
        # reconnect timeout (Clause AB.4)
        self._last_attempt: Dict[bytes, float] = {}

        # for the SC_Direct_Connect_Connection_Status property, initiated
        # connections by URI and accepted connections by Device UUID
        self.connection_status: Dict[Tuple[str, Any], SCDirectConnection] = {}

        # accepting direct connections needs the server credentials
        self.acceptor: Optional[SCDirectConnectAcceptor] = None
        if accept:
            self.acceptor = SCDirectConnectAcceptor(
                self,
                server_ssl_context,
                binding or "",
                inactivity_timeout=inactivity_timeout,
                failed_requests_size=failed_requests_size,
            )

        # Address-Resolution messages through the hub are answered by the
        # hub connector (Clause AB.3.3)
        hub_connector.accept_uris_source = self._accept_uris

    def _accept_uris(self) -> Optional[List[str]]:
        """The URIs returned in an Address-Resolution-ACK, None if direct
        connections are not accepted."""
        return list(self.accept_uris) if self.accept_enabled else None

    @property
    def failed_requests(self) -> List[Any]:
        return list(self.acceptor.failed_requests) if self.acceptor else []

    #
    #   lifecycle
    #

    async def start(self) -> None:
        """Start accepting direct connections, if enabled."""
        if _debug:
            SCNodeSwitch._debug("start")
        if self.acceptor is not None:
            await self.acceptor.start()

    async def close(self) -> None:
        """Disconnect every direct connection and stop accepting them."""
        if _debug:
            SCNodeSwitch._debug("close")
        initiated = list(self.initiated)
        for connector in initiated:
            await connector.local_disconnect()
        if initiated:
            await asyncio.gather(
                *(connector.finished.wait() for connector in initiated),
                return_exceptions=True,
            )
        if self.acceptor is not None:
            await self.acceptor.close()

    async def local_vmac_changed(self) -> None:
        """The node has a new VMAC, the direct connections were made with
        the old one."""
        if _debug:
            SCNodeSwitch._debug("local_vmac_changed")
        for peer in list(self.by_vmac.values()):
            await peer.local_disconnect()

    #
    #   outbound messages (Clause AB.4.2.1)
    #

    async def indication(self, pdu: PDU) -> None:
        """A BVLC message from the BVLL entity: a unicast for a node with a
        direct connection goes through it without the virtual addresses,
        everything else goes to the hub connector."""
        data = bytes(pdu.pduData)
        if len(data) >= 4:
            header = RawHeader(data)
            if (header.is_broadcast is False) and (header.destination is not None):
                peer = self.by_vmac.get(header.destination)
                if (peer is not None) and peer.is_connected():
                    if _debug:
                        SCNodeSwitch._debug(
                            "indication: direct to %s", header.destination.hex()
                        )
                    flags = header.control_flags & ~(
                        DESTINATION_VMAC_FLAG | ORIGINATING_VMAC_FLAG
                    )
                    await peer.send_raw(
                        bytes((data[0], flags)) + data[2:4] + data[header.rest_offset :]
                    )
                    return

        await self.request(pdu)

    #
    #   inbound messages (Clause AB.4.2.2)
    #

    async def confirmation(self, pdu: PDU) -> None:
        """A message from the hub connector goes up as it is."""
        await self.response(pdu)

    async def _deliver(self, peer_vmac: bytes, data: bytes) -> None:
        """A message from a direct connection goes up to the BVLL entity with
        the connection peer as the originating node and no destination,
        which is this node (Clause AB.4.2.2).  The connection peer is the
        only node a message on it can come from, one that names another
        originating node has already been rejected."""
        if _debug:
            SCNodeSwitch._debug("_deliver: direct from %s", peer_vmac.hex())
        header = RawHeader(data)
        flags = (header.control_flags | ORIGINATING_VMAC_FLAG) & ~DESTINATION_VMAC_FLAG
        await self.response(
            PDU(
                bytes((data[0], flags))
                + data[2:4]
                + peer_vmac
                + data[header.rest_offset :]
            )
        )

    #
    #   initiating direct connections (Clause AB.4.1)
    #

    async def resolve(
        self, vmac: SecureConnectAddress, timeout: Optional[float] = None
    ) -> List[str]:
        """Ask a node through the hub for the WebSocket URIs where it accepts
        direct connections.  Raises RuntimeError if it does not accept them."""
        return await self.hub_connector.address_resolution(vmac, timeout)

    def peer(self, vmac: SecureConnectAddress) -> Optional[Peer]:
        """The direct connection to a node, if there is one."""
        peer = self.by_vmac.get(vmac.addrAddr)
        if (peer is not None) and peer.is_connected():
            return peer
        return None

    async def connect(
        self, vmac: SecureConnectAddress, uris: Optional[List[str]] = None
    ) -> bool:
        """Establish a direct connection to a node, return True when there is
        one.  The URIs are those given, or configured for the node, or those
        returned by the node in an Address-Resolution-ACK, tried in order.
        The reconnect timeout is respected between attempts to the same node
        (Clause AB.4)."""
        if _debug:
            SCNodeSwitch._debug("connect %r %r", vmac, uris)
        if not self.initiate_enabled:
            raise RuntimeError("initiating direct connections is not enabled")
        key = vmac.addrAddr
        if key == self.local_vmac().addrAddr:
            raise ValueError("no direct connection to this node")
        if self.peer(vmac) is not None:
            return True

        if uris is None:
            uris = self.direct_connect_uris.get(key)
        if uris is None:
            try:
                uris = await self.resolve(vmac)
            except (RuntimeError, asyncio.TimeoutError) as err:
                SCNodeSwitch._warning("address resolution of %s: %r", vmac, err)
                return False
            if _debug:
                SCNodeSwitch._debug("    - resolved: %r", uris)
        if not uris:
            return False

        loop = asyncio.get_running_loop()
        for uri in uris:
            last = self._last_attempt.get(key)
            if last is not None:
                wait = last + self.hub_connector.minimum_reconnect_time - loop.time()
                if wait > 0:
                    if _debug:
                        SCNodeSwitch._debug("    - reconnect timeout %.1fs", wait)
                    await asyncio.sleep(wait)
            self._last_attempt[key] = loop.time()

            connector = DirectConnector(self, uri)
            self.initiated.append(connector)
            self._status_initiating(connector)
            asyncio.ensure_future(connector.run())

            waiters = [
                asyncio.ensure_future(connector.connected.wait()),
                asyncio.ensure_future(connector.finished.wait()),
            ]
            try:
                await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for waiter in waiters:
                    waiter.cancel()

            if connector.is_connected():
                assert connector.peer_vmac is not None
                if connector.peer_vmac.addrAddr != key:
                    SCNodeSwitch._warning(
                        "%s is %s, not %s",
                        uri,
                        connector.peer_vmac,
                        vmac,
                    )
                    await connector.local_disconnect()
                    continue
            if self.peer(vmac) is not None:
                return True

        return False

    async def disconnect(self, vmac: SecureConnectAddress) -> None:
        """End the direct connection to a node, if there is one, messages to
        it go through the hub again."""
        if _debug:
            SCNodeSwitch._debug("disconnect %r", vmac)
        peer = self.by_vmac.get(vmac.addrAddr)
        if peer is None:
            return
        await peer.local_disconnect()

        # wait for the connection to end, the Disconnect-ACK or the
        # disconnect wait timeout closes it (Clause AB.6.2)
        if isinstance(peer, DirectConnector):
            await peer.finished.wait()
        else:
            while peer.state != HubConnectionState.IDLE:
                await asyncio.sleep(0.01)

    #
    #   connection table
    #

    def _register(self, peer: Peer) -> bool:
        """Add a connected peer, False if there is already a direct connection
        to that node (Clause AB.1.6)."""
        vmac, device_uuid = _peer_vmac(peer), _peer_uuid(peer)
        assert (vmac is not None) and (device_uuid is not None)
        existing = self.by_uuid.get(device_uuid) or self.by_vmac.get(vmac)
        if (existing is not None) and (existing is not peer):
            return False
        self.by_vmac[vmac] = peer
        self.by_uuid[device_uuid] = peer
        return True

    def _unregister(self, peer: Peer) -> None:
        vmac, device_uuid = _peer_vmac(peer), _peer_uuid(peer)
        if (vmac is not None) and (self.by_vmac.get(vmac) is peer):
            del self.by_vmac[vmac]
        if (device_uuid is not None) and (self.by_uuid.get(device_uuid) is peer):
            del self.by_uuid[device_uuid]

    def _initiated_connected(self, connector: DirectConnector) -> None:
        if not self._register(connector):
            SCNodeSwitch._warning(
                "already a direct connection to %s, closing %s",
                connector.peer_vmac,
                connector.uri,
            )
            connector.duplicate = True
            asyncio.ensure_future(connector.local_disconnect())
            return
        SCNodeSwitch._info(
            "direct connection to %s at %s",
            connector.peer_vmac.addrAddr.hex() if connector.peer_vmac else "?",
            connector.uri,
        )

        status = self.connection_status[("initiated", connector.uri)]
        status.connectionState = SCConnectionState.connected
        status.connectTimestamp = DateTime.now()
        status.disconnectTimestamp = unspecified_datetime()
        status.peerAddress = connector.peer_address
        status.peerVMAC = connector.peer_vmac.addrAddr if connector.peer_vmac else None
        status.peerUUID = connector.peer_uuid.bytes if connector.peer_uuid else None
        status.error = None
        status.errorDetails = None
        self._status_changed()

    def _initiated_closed(self, connector: DirectConnector) -> None:
        was_registered = self.by_vmac.get(_peer_vmac(connector) or b"") is connector
        self._unregister(connector)
        if connector in self.initiated:
            self.initiated.remove(connector)

        status = self.connection_status.get(("initiated", connector.uri))
        if status is None:
            return
        if connector.duplicate:
            # the other direct connection to the node stays
            status.connectionState = SCConnectionState.notConnected
        elif status.connectionState == SCConnectionState.connected:
            if (not was_registered) or (connector.error is None):
                status.connectionState = SCConnectionState.notConnected
            else:
                status.connectionState = SCConnectionState.disconnectedWithErrors
            status.disconnectTimestamp = DateTime.now()
            SCNodeSwitch._info(
                "direct connection to %s closed",
                status.peerVMAC.hex() if status.peerVMAC else "?",
            )
        else:
            status.connectionState = SCConnectionState.failedToConnect
            status.connectTimestamp = DateTime.now()
        if (connector.error is not None) and (
            status.connectionState != SCConnectionState.notConnected
        ):
            error_class, error_code, details = connector.error
            status.error = ErrorType(errorClass=error_class, errorCode=error_code)
            status.errorDetails = details
        self._status_changed()

    def _accepted_connected(self, connection: AcceptedConnection) -> None:
        if not self._register(connection):  # type: ignore[arg-type]
            # the acceptor replaced a connection with the same Device UUID,
            # so this is a VMAC that another connection still uses
            asyncio.ensure_future(connection.local_disconnect())
            return
        assert connection.device_uuid is not None
        SCNodeSwitch._info(
            "direct connection from %s",
            connection.vmac.hex() if connection.vmac else "?",
        )
        self.connection_status[("accepted", connection.device_uuid)] = (
            SCDirectConnection(
                uri="",
                connectionState=SCConnectionState.connected,
                connectTimestamp=DateTime.now(),
                disconnectTimestamp=unspecified_datetime(),
                peerAddress=connection.peer_address,
                peerVMAC=connection.vmac,
                peerUUID=connection.device_uuid,
            )
        )
        self._status_changed()

    def _accepted_closed(
        self, connection: AcceptedConnection, was_accepted: bool
    ) -> None:
        was_registered = self.by_vmac.get(connection.vmac or b"") is connection
        self._unregister(connection)  # type: ignore[arg-type]
        if (not was_accepted) or (connection.device_uuid is None):
            return
        # a connection that was replaced, its entry is the new connection's
        if not was_registered:
            return
        status = self.connection_status.get(("accepted", connection.device_uuid))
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
        SCNodeSwitch._info(
            "direct connection from %s closed",
            connection.vmac.hex() if connection.vmac else "?",
        )
        self._status_changed()

    #
    #   status (Clause 12.56)
    #

    def _status_initiating(self, connector: DirectConnector) -> None:
        """An entry is added when a direct connection is initiated."""
        self.connection_status[("initiated", connector.uri)] = SCDirectConnection(
            uri=connector.uri,
            connectionState=SCConnectionState.notConnected,
            connectTimestamp=unspecified_datetime(),
            disconnectTimestamp=unspecified_datetime(),
        )
        self._status_changed()

    def _status_changed(self) -> None:
        if self.on_status_change is not None:
            try:
                self.on_status_change(
                    list(self.connection_status.values()), self.failed_requests
                )
            except Exception as err:
                SCNodeSwitch._exception("status change callback failed: %r", err)
