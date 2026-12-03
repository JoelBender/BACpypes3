#!/usr/bin/python

"""
Secure Connect
"""

import asyncio
from asyncio.tasks import Task
import enum
import uuid
import websockets

from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Set

from ..debugging import ModuleLogger, bacpypes_debugging

from ..comm import Client, Server, ServiceAccessPoint
from ..errors import DecodingError
from ..pdu import (
    Address,
    LocalBroadcast,
    PDU,
    SecureConnectAddress,
    VirtualAddress,
)
from ..basetypes import ErrorClass, ErrorCode

from .bvll import (
    LPCI,
    LPDU,
    BVLCDecodingError,
    HeaderOption,
    HelloHeaderOption,
    pdu_types,
    AddressResolution,
    Advertisement,
    AdvertisementSolicitation,
    ConnectRequest,
    ConnectAccept,
    DisconnectRequest,
    DisconnectACK,
    HeartbeatRequest,
    HeartbeatACK,
    Result,
    EncapsulatedNPDU,
)
from .tls import check_directly_signed, require_wss


# some debugging
_debug = 0
_log = ModuleLogger(globals())


if TYPE_CHECKING:
    WebSocketQueue = asyncio.Queue[PDU]
else:
    WebSocketQueue = asyncio.Queue


@bacpypes_debugging
class WebSocketClient(Server[PDU]):
    """
    This generic WebSocket client attempts to establish and maintain a
    connection to a server.  It is subclassed for direct connect and hub
    connections.
    """

    _debug: Callable[..., None]
    _exception: Callable[..., None]

    uri: str
    kwargs: Any

    def __init__(self, switch: "SCNodeSwitch", uri: str, **kwargs: Any) -> None:
        if _debug:
            WebSocketClient._debug("__init__ %r %r %r", switch, uri, kwargs)

        self.switch = switch
        self.uri = uri
        self.kwargs = kwargs

        # EOF is set when processing is complete
        self.eof = asyncio.Event()

        # set the stop event to stop the task, wait for EOF to be done
        self.stop = asyncio.Event()
        self.stop.clear()

        # create a task for the connection
        # self.websocket_task = asyncio.create_task(self.websocket_loop())

        # create the task and save it so it can be canceled
        self.client_task = asyncio.ensure_future(self.websocket_loop())
        if _debug:
            SCNodeSwitch._debug("    - client_task: %r", self.client_task)

        # queue for outbound messages
        self.outgoing: WebSocketQueue = asyncio.Queue()

    async def indication(self, pdu: PDU) -> None:
        if _debug:
            WebSocketClient._debug("indication %r", pdu)

        # transfer the PDU to the outgoing queue
        await self.outgoing.put(pdu.pduData)

    async def websocket_loop(self) -> None:
        """The websocket_loop runs as a task opening and maintaining a
        connection to the server.  It waits for incoming messages and sends
        them up the stack, for downstream messages and sends them to the server,
        or for the stop event to be set.
        """
        if _debug:
            WebSocketClient._debug("websocket_loop")

        # loop around making new connections if necessary
        while True:
            try:
                if _debug:
                    WebSocketClient._debug("    - connection attempt")

                async with websockets.connect(self.uri, **self.kwargs) as websocket:
                    if _debug:
                        WebSocketClient._debug("    - connected: %r", websocket)

                    # loop around sending and receiving PDUs (bytes)
                    while True:
                        incoming: asyncio.Future = asyncio.ensure_future(
                            websocket.recv()
                        )
                        outgoing: asyncio.Future = asyncio.ensure_future(
                            self.outgoing.get()
                        )

                        stop_wait: asyncio.Future = asyncio.ensure_future(
                            self.stop.wait()
                        )

                        if _debug:
                            WebSocketClient._debug("    - waiting")
                        done, pending = await asyncio.wait(
                            [incoming, outgoing, stop_wait],
                            return_when=asyncio.FIRST_COMPLETED,
                        )

                        # cancel pending tasks to avoid leaking them
                        for task in pending:
                            task.cancel()

                        # send incoming messages up the stack
                        if incoming in done:
                            try:
                                pdu = incoming.result()
                                if _debug:
                                    WebSocketClient._debug("    - incoming: %r", pdu)
                            except websockets.ConnectionClosedOK:
                                if _debug:
                                    WebSocketClient._debug("    - connection closed")
                                break
                            else:
                                await self.switch.confirmation(PDU(pdu, source=self))

                        # send downsteam messages to the server, None means stop
                        if outgoing in done:
                            try:
                                pdu = outgoing.result()
                                if _debug:
                                    WebSocketClient._debug("    - outgoing: %r", pdu)
                                if pdu is None:
                                    self.stop.set()
                                else:
                                    await websocket.send(pdu)
                            except websockets.ConnectionClosedOK:
                                if _debug:
                                    WebSocketClient._debug("    - connection closed")
                                break

                        if self.stop.is_set():
                            if _debug:
                                WebSocketClient._debug("    - stopping")
                            break

            except asyncio.CancelledError:
                _log.warning("websocket_loop canceled")
                break
            except websockets.exceptions.ConnectionClosedOK:
                if _debug:
                    WebSocketClient._debug("    - connection closed")
                _log.warning("websocket_loop connection closed")
            except ConnectionRefusedError:
                _log.warning("websocket_loop connection refused")
                if None in self.outgoing._queue:  # type: ignore[attr-defined]
                    self.stop.set()
                else:
                    await asyncio.sleep(5.0)
            # except Exception as err:
            #     _log.warning("websocket_loop exception: {!r}".format(err))
            #     for filename, lineno, fn, _ in traceback.extract_stack()[:-1]:
            #         _log.warning("    %-20s  %s:%s", fn, filename.split('/')[-1], lineno)

            # if an EOF was received, do not try to reconnect
            if self.stop.is_set():
                break

        # we're all done
        self.eof.set()

    async def close(self):
        if _debug:
            WebSocketClient._debug("close")

        # tell the loop to stop, the connection is closed when the websocket
        # context exits
        self.stop.set()
        if _debug:
            WebSocketClient._debug("    - stop is set")

        # wait for the end-of-file event
        await self.eof.wait()
        if _debug:
            WebSocketClient._debug("   - eof: %r", self.eof)


@bacpypes_debugging
class SCDirectConnectClient(WebSocketClient):
    """
    This is the initiating side of a direct connection.
    """

    _debug: Callable[..., None]
    _exception: Callable[..., None]

    def __init__(self, switch: "SCNodeSwitch", uri: str, **kwargs: Any) -> None:
        if _debug:
            SCDirectConnectClient._debug("__init__")
        WebSocketClient.__init__(
            self,
            switch,
            uri,
            subprotocols=[websockets.Subprotocol("dc.bsc.bacnet.org")],
            **kwargs,
        )


@bacpypes_debugging
class SCHubClient(WebSocketClient):
    """
    This is the initiating side of a hub connection.
    """

    _debug: Callable[..., None]
    _exception: Callable[..., None]

    def __init__(self, switch: "SCNodeSwitch", uri: str, **kwargs: Any) -> None:
        if _debug:
            SCHubClient._debug("__init__")
        WebSocketClient.__init__(
            self,
            switch,
            uri,
            subprotocols=[websockets.Subprotocol("hub.bsc.bacnet.org")],
            **kwargs,
        )


@bacpypes_debugging
class WebSocketServer:
    _debug: Callable[..., None]
    _exception: Callable[..., None]

    def __init__(self, switch: "SCNodeSwitch", websocket, path) -> None:
        if _debug:
            WebSocketServer._debug("__init__ %r %r %r", switch, websocket, path)

        self.switch = switch
        self.websocket = websocket
        self.path = path

        # EOF is set when processing is complete
        self.eof = asyncio.Event()

        # set the stop event to stop the task, wait for EOF to be done
        self.stop = asyncio.Event()
        self.stop.clear()
        self.websocket_task = asyncio.create_task(self.websocket_loop())

        self.outgoing: WebSocketQueue = asyncio.Queue()

    async def indication(self, pdu: PDU) -> None:
        if _debug:
            WebSocketServer._debug("indication %r", pdu)

        # transfer the PDU to the outgoing queue
        await self.outgoing.put(pdu.pduData)

    async def websocket_loop(self) -> None:
        """The websocket_loop runs as a task opening and maintaining a
        connection to the server.  It waits for incoming messages and sends
        them up the stack, for downstream messages and sends them to the server,
        or for the stop event to be set.
        """
        if _debug:
            WebSocketServer._debug("websocket_loop")

        # loop around sending and receiving PDUs (bytes)
        while True:
            try:
                incoming: asyncio.Future = asyncio.ensure_future(self.websocket.recv())
                outgoing: asyncio.Future = asyncio.ensure_future(self.outgoing.get())
                stop_wait: asyncio.Future = asyncio.ensure_future(self.stop.wait())
                done, pending = await asyncio.wait(
                    [incoming, outgoing, stop_wait],
                    return_when=asyncio.FIRST_COMPLETED,
                )

                # cancel pending tasks to avoid leaking them
                for task in pending:
                    task.cancel()

                # send incoming messages up the stack
                if incoming in done:
                    try:
                        pdu = incoming.result()
                        if _debug:
                            WebSocketServer._debug("    - incoming: %r", pdu)

                        await self.switch.confirmation(PDU(pdu, source=self))
                    except websockets.ConnectionClosedOK:
                        if _debug:
                            WebSocketServer._debug("    - connection closed")
                        break

                # send downsteam messages to the server, None means stop
                if outgoing in done:
                    try:
                        pdu = outgoing.result()
                        if _debug:
                            WebSocketServer._debug("    - outgoing: %r", pdu)
                        if pdu is None:
                            self.stop.set()
                        else:
                            await self.websocket.send(pdu)
                    except websockets.ConnectionClosedOK:
                        if _debug:
                            WebSocketServer._debug("    - connection closed")
                        break

                if self.stop.is_set():
                    if _debug:
                        WebSocketServer._debug("    - stopping")
                    break

            except asyncio.CancelledError:
                WebSocketServer._exception("websocket_loop canceled")
                break
            except websockets.exceptions.ConnectionClosedOK:
                if _debug:
                    WebSocketServer._debug("    - connection closed")
                WebSocketServer._exception("websocket_loop connection closed")
                break
            # except Exception as err:
            #     _log.warning("websocket_loop exception: {!r}".format(err))
            #     for filename, lineno, fn, _ in traceback.extract_stack()[:-1]:
            #         _log.warning("    %-20s  %s:%s", fn, filename.split('/')[-1], lineno)

            # if an EOF was received, do not try to reconnect
            if self.stop.is_set():
                break

        # normal close
        await self.websocket.close()
        if _debug:
            WebSocketServer._debug("    - loop finished")

        # we're all done
        self.eof.set()

    async def close(self):
        if _debug:
            WebSocketServer._debug("close")

        self.stop.set()
        if _debug:
            WebSocketServer._debug("    - stop is set")

        await self.eof.wait()
        if _debug:
            WebSocketServer._debug("   - eof: %r", self.eof)


@bacpypes_debugging
class SCDirectConnectServer(WebSocketServer):
    """
    This is the listening side of a direct connection for a specific client.
    """

    pass


@bacpypes_debugging
class SCHubServer(WebSocketServer):
    """
    This is the listening side of a hub connection for a specific client.
    """

    pass


@bacpypes_debugging
class SCServiceAccessPoint(ServiceAccessPoint):
    """
    This Service Access Point interface is shared with both the direct connect
    and hub service access points and provides the registration list for the
    connect peers and hub clients.
    """

    _debug: Callable[..., None]
    connected_servers: Set[WebSocketServer]

    def __init__(self) -> None:
        if _debug:
            SCServiceAccessPoint._debug("__init__")
        super().__init__()

        # no connected servers
        self.connected_servers = set()

    async def register(self, server: WebSocketServer) -> None:
        if _debug:
            SCServiceAccessPoint._debug("register %r", server)

        # add it to the set of connected servers
        self.connected_servers.add(server)

    async def unregister(self, server: WebSocketServer) -> None:
        if _debug:
            SCServiceAccessPoint._debug("unregister %r", server)

        # remove it from the set of connected servers
        self.connected_servers.remove(server)


@bacpypes_debugging
class SCDirectConnectServiceAccessPoint(SCServiceAccessPoint):
    pass


@bacpypes_debugging
class SCHubServiceAccessPoint(SCServiceAccessPoint):
    pass


@bacpypes_debugging
class SCNodeSwitch(Server[PDU]):
    _debug: Callable[..., None]
    _exception: Callable[..., None]

    host: str
    port: int
    server_task: Optional[asyncio.Future]

    def __init__(
        self,
        host: str = "localhost",
        port: int = 8765,
        dc_support: bool = False,
        hub_support: bool = False,
    ) -> None:
        if _debug:
            SCNodeSwitch._debug("__init__")
        super().__init__()

        self.host = host
        self.port = port

        # create the service access points
        self.dc_sap = SCDirectConnectServiceAccessPoint()
        self.hub_sap = SCHubServiceAccessPoint()

        subprotocols: List[websockets.Subprotocol] = []
        if dc_support:  # will this support incoming direct connections
            subprotocols.append(websockets.Subprotocol("dc.bsc.bacnet.org"))
        if hub_support:  # will this support incoming hub connections
            subprotocols.append(websockets.Subprotocol("hub.bsc.bacnet.org"))

        if not subprotocols:
            self.server_task = None
        else:
            # this function will be turned into a task
            start_server = websockets.serve(
                self.dispatcher,
                host,
                port,
                subprotocols=subprotocols,
            )
            if _debug:
                SCNodeSwitch._debug("    - start_server: %r", start_server)

            # create the task and save it so it can be canceled
            self.server_task = asyncio.ensure_future(start_server)
            if _debug:
                SCNodeSwitch._debug("    - server_task: %r", self.server_task)

    async def dispatcher(self, websocket, path) -> None:
        if _debug:
            SCNodeSwitch._debug(
                "dispatcher %r %r %r", websocket, websocket.subprotocol, path
            )

        client_sap: SCServiceAccessPoint
        client_server: WebSocketServer

        if websocket.subprotocol == "dc.bsc.bacnet.org":
            client_sap = self.dc_sap
            client_server = SCDirectConnectServer(self, websocket, path)

        elif websocket.subprotocol == "hub.bsc.bacnet.org":
            client_sap = self.hub_sap
            client_server = SCHubServer(self, websocket, path)

        else:
            await websocket.close(code=1002)
            return

        # register the server to its service access point
        await client_sap.register(client_server)

        # wait for the server to do its thing
        await client_server.eof.wait()

        # unregister the server from its service access point
        await client_sap.unregister(client_server)

    async def indication(self, pdu: PDU) -> None:
        """
        Downstream messages from the network layer.
        """
        if _debug:
            SCNodeSwitch._debug("indication %r", pdu)
        assert isinstance(pdu.pduDestination, (WebSocketClient, WebSocketServer))

        # transfer the PDU to the client/server
        await pdu.pduDestination.indication(pdu)

    async def confirmation(self, pdu: PDU) -> None:
        """
        Upstream messages from one of the clients or servers.
        """
        if _debug:
            SCNodeSwitch._debug("confirmation %r", pdu)

        # send the message upstream
        await self.response(pdu)

    def connect_to_device(self, uri: str) -> SCDirectConnectClient:
        """
        Initiate a connection to another device.
        """
        return SCDirectConnectClient(self, uri)

    def connect_to_hub(self, uri: str) -> SCHubClient:
        """
        Initiate a connection to a hub.
        """
        return SCHubClient(self, uri)

    async def close(self) -> None:
        """
        This should shutdown all of the clients and servers.
        """
        if _debug:
            SCNodeSwitch._debug("close")

        # cancel the server task
        if self.server_task:
            self.server_task.cancel()


@bacpypes_debugging
class SCBVLLServiceAccessPoint(Client[LPDU], Server[PDU], ServiceAccessPoint):
    """
    BACnet/SC Virtual Link Layer entity (BVLL entity, see Clause AB.1.1.1).

    This is the SC equivalent of the IPv4 BIPNormal service access point.  It
    is stacked on a BVLLCodec: as a server (top) it exchanges NPDUs with the
    network layer using BACnet addresses; as a client (bottom) it exchanges
    LPDUs with the codec, wrapping outgoing NPDUs in Encapsulated-NPDU BVLC
    messages and mapping BACnet addresses to 6-octet VMAC addresses.

    The node is identified in the BACnet/SC network by its VMAC.  Control BVLC
    messages (Connect, Heartbeat, ...) are handled below the codec by the hub
    connector and do not reach this layer.
    """

    _debug: Callable[..., None]
    _warning: Callable[..., None]

    local_vmac: SecureConnectAddress

    def __init__(
        self,
        local_vmac: SecureConnectAddress,
        *,
        sapID: Optional[str] = None,
        cid: Optional[str] = None,
        sid: Optional[str] = None,
    ) -> None:
        if _debug:
            SCBVLLServiceAccessPoint._debug("__init__ %r", local_vmac)
        Client.__init__(self, cid=cid)
        Server.__init__(self, sid=sid)
        ServiceAccessPoint.__init__(self, sapID=sapID)

        self.local_vmac = local_vmac
        self._message_id = 0

    def _next_message_id(self) -> int:
        message_id = self._message_id
        self._message_id = (self._message_id + 1) & 0xFFFF
        return message_id

    async def indication(self, pdu: PDU) -> None:
        """Downstream from the network layer: wrap the NPDU in an
        Encapsulated-NPDU BVLC message addressed by VMAC."""
        if _debug:
            SCBVLLServiceAccessPoint._debug("indication %r", pdu)

        destination = pdu.pduDestination

        # determine the destination VMAC
        if destination is None or destination.addrType == Address.localBroadcastAddr:
            dest_vmac = SecureConnectAddress(SecureConnectAddress.local_broadcast)
        elif destination.addrType == Address.localStationAddr:
            # all zeros is not a device VMAC (Clauses AB.1.5.2, H.7.3)
            if not SecureConnectAddress.is_device_vmac(destination.addrAddr):
                SCBVLLServiceAccessPoint._warning(
                    "invalid VMAC address: %r", destination
                )
                return
            dest_vmac = SecureConnectAddress(destination.addrAddr)
        else:
            SCBVLLServiceAccessPoint._warning(
                "invalid destination address: %r", destination
            )
            return

        # wrap the NPDU
        lpdu = EncapsulatedNPDU(pdu.pduData)
        lpdu.bvlcMessageID = self._next_message_id()
        lpdu.bvlcDestinationVirtualAddress = dest_vmac
        # the node is the originator, so the originating VMAC is absent; the
        # hub function inserts it when forwarding (Clause AB.5.4)
        lpdu.bvlcOriginatingVirtualAddress = None
        lpdu.pduUserData = pdu.pduUserData
        if _debug:
            SCBVLLServiceAccessPoint._debug("    - lpdu: %r", lpdu)

        # send it downstream
        await self.request(lpdu)

    async def confirmation(self, lpdu: LPDU) -> None:
        """Upstream from the codec: unwrap Encapsulated-NPDU BVLC messages and
        present the NPDU to the network layer."""
        if _debug:
            SCBVLLServiceAccessPoint._debug("confirmation %r", lpdu)

        # only NPDU-bearing messages are presented to the network layer; any
        # control message reaching this layer is unexpected and ignored
        if not isinstance(lpdu, EncapsulatedNPDU):
            if _debug:
                SCBVLLServiceAccessPoint._debug("    - not an NPDU, ignored")
            return

        # a unicast message from the hub for this node has no destination,
        # one with a destination other than the broadcast VMAC is dropped
        # (Clause AB.5.4)
        dest_vmac = lpdu.bvlcDestinationVirtualAddress
        is_broadcast = (
            dest_vmac is not None
            and dest_vmac.addrAddr == SecureConnectAddress.local_broadcast
        )
        if (dest_vmac is not None) and (not is_broadcast):
            if _debug:
                SCBVLLServiceAccessPoint._debug("    - not for this node, dropped")
            return

        # no destination options are supported, those that must be understood
        # are rejected for unicast messages and broadcasts are ignored
        # (Clause AB.3.1.4)
        for option in lpdu.bvlcDestinationOptions:
            if option.must_understand:
                if _debug:
                    SCBVLLServiceAccessPoint._debug(
                        "    - header not understood: %r", option
                    )
                if not is_broadcast:
                    await self._header_not_understood(lpdu, option)
                return

        # the source is the originating VMAC (inserted by the hub) or, absent
        # that, the connection peer as tagged by the transport
        origin = lpdu.bvlcOriginatingVirtualAddress
        if origin is not None:
            source: Optional[Address] = SecureConnectAddress(origin.addrAddr)
        else:
            source = lpdu.pduSource

        # a broadcast destination maps to a local broadcast, otherwise the
        # message was addressed to this node
        destination: Optional[Address]
        if is_broadcast:
            destination = LocalBroadcast()
        else:
            destination = self.local_vmac

        pdu = PDU(
            lpdu.pduData,
            source=source,
            destination=destination,
            user_data=lpdu.pduUserData,
        )
        if _debug:
            SCBVLLServiceAccessPoint._debug("    - pdu: %r", pdu)

        # send it upstream
        await self.response(pdu)

    async def _header_not_understood(self, lpdu: LPDU, option: HeaderOption) -> None:
        """Return a BVLC-Result NAK for a destination option that must be
        understood but is not supported (Clause AB.3.1.4).  The response goes
        to the originating node, or to the connection peer if there is no
        originating address (Clause AB.3.1.2)."""
        nak = Result(
            result_function=lpdu.bvlcFunction,
            result_code=0x01,
            error_header_marker=option.header_marker,
            error_class=ErrorClass.communication,
            error_code=ErrorCode.headerNotUnderstood,
        )
        nak.bvlcMessageID = lpdu.bvlcMessageID
        nak.bvlcDestinationVirtualAddress = lpdu.bvlcOriginatingVirtualAddress
        if _debug:
            SCBVLLServiceAccessPoint._debug("    - nak: %r", nak)

        await self.request(nak)

    async def sap_indication(self, lpdu: LPDU) -> None:
        if _debug:
            SCBVLLServiceAccessPoint._debug("sap_indication %r", lpdu)

        # a request initiated by an application service element, send downstream
        await self.request(lpdu)

    async def sap_confirmation(self, lpdu: LPDU) -> None:
        if _debug:
            SCBVLLServiceAccessPoint._debug("sap_confirmation %r", lpdu)

        # a response from an application service element, send downstream
        await self.request(lpdu)


class HubConnectorState(enum.Enum):
    IDLE = "idle"
    AWAITING_WEBSOCKET = "awaiting-websocket"
    AWAITING_ACCEPT = "awaiting-accept"
    CONNECTED = "connected"
    DISCONNECTING = "disconnecting"


# WebSocket subprotocol names, see Clause AB.7.1
HUB_SUBPROTOCOL = "hub.bsc.bacnet.org"
DIRECT_CONNECT_SUBPROTOCOL = "dc.bsc.bacnet.org"

# WebSocket close status codes used (Clauses AB.7.5.3 and AB.7.5.5)
WEBSOCKET_CLOSE_PROTOCOL_ERROR = 1002
WEBSOCKET_CLOSE_DATA_NOT_ACCEPTED = 1003
WEBSOCKET_CLOSE_POLICY_VIOLATION = 1008

# the largest WebSocket message accepted before the connection is closed
# with 1009, messages longer than the maximum BVLC length but within this
# are discarded rather than ending the connection (Clause AB.7.5.3)
WEBSOCKET_MAX_MESSAGE_SIZE = 1 << 20

# hub connector states, matching the BACnetSCHubConnectorState enumeration
# and the 'Hub Connection Status' of an Advertisement (Clause AB.2.8)
HUB_CONNECTOR_NO_CONNECTION = 0
HUB_CONNECTOR_CONNECTED_PRIMARY = 1
HUB_CONNECTOR_CONNECTED_FAILOVER = 2

# response messages are never answered with a BVLC-Result (Clauses AB.2 and
# AB.3.1.1)
RESPONSE_FUNCTIONS = frozenset(
    (
        LPCI.result,
        LPCI.addressResolutionACK,
        LPCI.connectAccept,
        LPCI.disconnectACK,
        LPCI.heartbeatACK,
    )
)

# messages that are only exchanged with the connection peer and never carry
# virtual addresses (Clauses AB.2.10 to AB.2.15)
CONNECTION_FUNCTIONS = frozenset(
    (
        LPCI.connectRequest,
        LPCI.connectAccept,
        LPCI.disconnectRequest,
        LPCI.disconnectACK,
        LPCI.heartbeatRequest,
        LPCI.heartbeatACK,
    )
)

# the only messages that can be broadcast (Clauses AB.2.5 and AB.2.16)
BROADCAST_FUNCTIONS = frozenset((LPCI.encapsulatedNPDU, LPCI.proprietaryMessage))


class RawHeader:
    """
    The fixed part of a BVLC message header read straight from the octets,
    so a message that does not decode can still be answered with a NAK that
    is correctly addressed (Clause AB.3.1.5).
    """

    function: int
    control_flags: int
    message_id: int

    # the 'Originating Virtual Address', None if absent or cut off, and
    # False when it is present but cut off so a NAK cannot be addressed
    origin: Optional[bytes]
    addressable: bool

    # False for a unicast, True for a broadcast, None if the destination is
    # cut off and cannot be read
    is_broadcast: Optional[bool]

    def __init__(self, data: bytes) -> None:
        self.function = data[0]
        self.control_flags = data[1]
        self.message_id = int.from_bytes(data[2:4], "big")

        offset = 4
        self.origin = None
        self.addressable = True
        if self.control_flags & 0x08:
            if len(data) >= offset + 6:
                self.origin = bytes(data[offset : offset + 6])
            else:
                self.addressable = False
            offset += 6

        self.is_broadcast = False
        if self.control_flags & 0x04:
            destination = bytes(data[offset : offset + 6])
            if len(destination) == 6:
                self.is_broadcast = destination == SecureConnectAddress.local_broadcast
            else:
                self.is_broadcast = None


@bacpypes_debugging
class SCHubConnector(Server[PDU]):
    """
    BACnet/SC hub connector (see Clauses AB.1.1.2 and AB.5).

    Maintains a single hub connection at a time, preferring the primary hub
    and falling back to the failover hub.  Runs the initiating-peer BACnet/SC
    connection state machine (Clause AB.6.2.2), keeps the connection alive with
    heartbeats (Clause AB.6.3), and forwards Encapsulated-NPDU BVLC messages
    to and from the codec above it.  Control BVLC messages are consumed here
    and are not passed up the stack.

    This class deals in encoded BVLC bytes.  The real WebSocket transport is
    provided by ``_connect``; the state machine is driven by the ``_fsm_*``
    handlers which can be exercised directly in tests without a live socket.
    """

    _debug: Callable[..., None]
    _warning: Callable[..., None]
    _exception: Callable[..., None]

    def __init__(
        self,
        vmac: SecureConnectAddress,
        device_uuid: uuid.UUID,
        primary_hub_uri: str,
        failover_hub_uri: Optional[str] = None,
        *,
        ssl_context: Any = None,
        maximum_bvlc_length: int = 1497,
        maximum_npdu_length: int = 1476,
        connect_wait_timeout: float = 10.0,
        heartbeat_timeout: float = 30.0,
        disconnect_wait_timeout: float = 10.0,
        minimum_reconnect_time: float = 10.0,
        maximum_reconnect_time: float = 600.0,
        on_vmac_change: Optional[Callable[[SecureConnectAddress], None]] = None,
        on_connector_state_change: Optional[Callable[[int], None]] = None,
        sid: Optional[str] = None,
    ) -> None:
        if _debug:
            SCHubConnector._debug(
                "__init__ %r %r %r", vmac, primary_hub_uri, failover_hub_uri
            )
        Server.__init__(self, sid)

        # the node's own VMAC must be a valid device VMAC (Clause H.7.3)
        if not SecureConnectAddress.is_device_vmac(vmac.addrAddr):
            raise ValueError(f"invalid VMAC for a BACnet/SC node: {vmac}")

        self.vmac = vmac
        self.device_uuid = device_uuid
        self.on_vmac_change = on_vmac_change
        self.on_connector_state_change = on_connector_state_change

        # hub URIs, primary first
        self._uris = [primary_hub_uri]
        if failover_hub_uri:
            self._uris.append(failover_hub_uri)
        self._uri_index = 0

        self.ssl_context = ssl_context
        self.maximum_bvlc_length = maximum_bvlc_length
        self.maximum_npdu_length = maximum_npdu_length
        self.connect_wait_timeout = connect_wait_timeout
        self.heartbeat_timeout = heartbeat_timeout
        self.disconnect_wait_timeout = disconnect_wait_timeout
        self.minimum_reconnect_time = minimum_reconnect_time
        self.maximum_reconnect_time = maximum_reconnect_time

        # connection state
        self._state = HubConnectorState.IDLE
        self._connector_state_code = HUB_CONNECTOR_NO_CONNECTION
        self._conn: Any = None
        self._message_id = 0
        self._timers: Dict[str, Task] = {}

        # information learned from the hub in the Connect-Accept, including
        # the capabilities in its Hello option (Clause AB.2.3.1.2)
        self.peer_vmac: Optional[SecureConnectAddress] = None
        self.peer_uuid: Optional[uuid.UUID] = None
        self.peer_capabilities: Optional[int] = None

        # the latest Advertisement from each node, keyed by its VMAC, the
        # hub function itself is the key None (Clause AB.3.2)
        self.peer_advertisements: Dict[
            Optional[SecureConnectAddress], Advertisement
        ] = {}

        # set while a hub connection is fully established
        self.connected = asyncio.Event()

        # set when the hub acknowledges a Disconnect-Request
        self._disconnect_ack: Optional[asyncio.Event] = None

        # while connected to the failover hub the primary hub is retried, a
        # WebSocket connection to it is handed over to the run loop
        self._primary_task: Optional[Task] = None
        self._primary_conn: Any = None

        # lifecycle
        self._closing = False
        self._run_task: Optional[Task] = None

    #
    #   message id and encoding helpers
    #

    def _next_message_id(self) -> int:
        message_id = self._message_id
        self._message_id = (self._message_id + 1) & 0xFFFF
        return message_id

    async def _send(self, lpdu: LPDU) -> None:
        """Encode and send a BVLC message on the active connection."""
        conn = self._conn
        if conn is None:
            if _debug:
                SCHubConnector._debug("    - no connection, dropping %r", lpdu)
            return
        data = lpdu.encode().pduData
        await conn.send(bytes(data))

    @staticmethod
    def _decode(data: bytes) -> LPDU:
        pdu = PDU(data)
        lpci = LPCI.decode(pdu)
        lpdu = pdu_types[lpci.bvlcFunction].decode(pdu)
        LPCI.update(lpdu, lpci)
        return lpdu

    #
    #   timers
    #

    def _start_timer(self, name: str, delay: float, callback: Callable) -> None:
        self._cancel_timer(name)

        async def _timer() -> None:
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                return
            await callback()

        self._timers[name] = asyncio.ensure_future(_timer())

    def _cancel_timer(self, name: str) -> None:
        # a timer callback that closes the connection cancels all of the
        # timers, but must not cancel itself while it is still closing
        task = self._timers.pop(name, None)
        if (task is not None) and (task is not asyncio.current_task()):
            task.cancel()

    def _cancel_all_timers(self) -> None:
        for name in list(self._timers):
            self._cancel_timer(name)

    #
    #   downstream (from the codec / SAP)
    #

    async def indication(self, pdu: PDU) -> None:
        """A BVLC message (Encapsulated-NPDU) from the SAP, send it to the
        hub if the connection is established."""
        if _debug:
            SCHubConnector._debug("indication %r", pdu)

        if self._state != HubConnectorState.CONNECTED:
            if _debug:
                SCHubConnector._debug("    - not connected, dropping")
            return

        conn = self._conn
        if conn is not None:
            await conn.send(bytes(pdu.pduData))

    #
    #   connection state machine (Clause AB.6.2.2, initiating peer)
    #

    async def _fsm_ws_established(self) -> None:
        """A WebSocket connection was established: send a Connect-Request and
        wait for the Connect-Accept.  The Connect-Request carries a Hello
        option, this node relays no identities (Clause AB.2.3.1.2)."""
        if _debug:
            SCHubConnector._debug("_fsm_ws_established")

        request = ConnectRequest(
            vmac_address=VirtualAddress(self.vmac.addrAddr),
            device_uuid=self.device_uuid,
            maximum_bvlc_length=self.maximum_bvlc_length,
            maximum_npdu_length=self.maximum_npdu_length,
        )
        request.bvlcMessageID = self._next_message_id()
        request.bvlcDestinationOptions = [HelloHeaderOption(capabilities=0)]
        await self._send(request)

        self._state = HubConnectorState.AWAITING_ACCEPT
        self._start_timer(
            "connect_wait", self.connect_wait_timeout, self._fsm_connect_wait_timeout
        )

    async def _fsm_connect_wait_timeout(self) -> None:
        if _debug:
            SCHubConnector._debug("_fsm_connect_wait_timeout")
        await self._close_connection()

    #
    #   inbound messages (Clause AB.3)
    #

    async def _fsm_message(self, data: bytes) -> None:
        """A BVLC message was received from the hub.  It is decoded and
        checked here once (Clause AB.3.1.5), control messages are handled, and
        only valid Encapsulated-NPDU messages go up the stack.  Nothing a peer
        sends ends the connection other than through the state machine."""
        # any received message counts as connection liveness
        self._restart_heartbeat()

        # longer than this node accepts, discarded and not processed
        # (Clause AB.7.5.3)
        if len(data) > self.maximum_bvlc_length:
            SCHubConnector._warning(
                "BVLC message of %d octets exceeds the maximum BVLC length %d, discarded",
                len(data),
                self.maximum_bvlc_length,
            )
            return

        # without a Message ID there is nothing to answer (Clause AB.3.1.5)
        if len(data) < 4:
            SCHubConnector._warning("BVLC message without a Message ID discarded")
            return

        header = RawHeader(data)

        # a message from an invalid VMAC is neither processed nor answered,
        # a reply would go to every node (Clauses AB.1.5.2, H.7.3)
        if (header.origin is not None) and (
            not SecureConnectAddress.is_device_vmac(header.origin)
        ):
            SCHubConnector._warning(
                "BVLC message from invalid VMAC %s discarded", header.origin.hex()
            )
            return

        pdu = PDU(bytes(data))
        try:
            lpci = LPCI.decode(pdu)
            lpdu_class = pdu_types.get(lpci.bvlcFunction)
            if lpdu_class is None:
                raise BVLCDecodingError(
                    f"unknown BVLC function {lpci.bvlcFunction}",
                    ErrorCode.bvlcFunctionUnknown,
                )
            lpdu = lpdu_class.decode(pdu)
            LPCI.update(lpdu, lpci)
        except BVLCDecodingError as err:
            await self._reject(header, err.error_code, str(err))
            return
        except DecodingError as err:
            await self._reject(header, ErrorCode.messageIncomplete, str(err))
            return
        if _debug:
            SCHubConnector._debug("_fsm_message %r", lpdu)

        # broadcasts of other messages and unicasts for another node are
        # dropped (Clauses AB.3.1.2 and AB.5.4)
        if header.is_broadcast:
            if lpdu.bvlcFunction not in BROADCAST_FUNCTIONS:
                if _debug:
                    SCHubConnector._debug("    - unexpected broadcast, dropped")
                return
        elif lpdu.bvlcDestinationVirtualAddress is not None:
            if _debug:
                SCHubConnector._debug("    - not for this node, dropped")
            return

        if not await self._validate(lpdu, header, len(pdu.pduData)):
            return

        if isinstance(lpdu, EncapsulatedNPDU):
            await self._forward_npdu(data)
        elif isinstance(lpdu, ConnectAccept):
            await self._handle_connect_accept(lpdu)
        elif isinstance(lpdu, Result):
            await self._handle_result(lpdu)
        elif isinstance(lpdu, HeartbeatRequest):
            await self._handle_heartbeat_request(lpdu)
        elif isinstance(lpdu, HeartbeatACK):
            self._cancel_timer("heartbeat_ack")
        elif isinstance(lpdu, DisconnectRequest):
            await self._handle_disconnect_request(lpdu)
        elif isinstance(lpdu, DisconnectACK):
            await self._handle_disconnect_ack(lpdu)
        elif isinstance(lpdu, AdvertisementSolicitation):
            await self._handle_advertisement_solicitation(lpdu)
        elif isinstance(lpdu, Advertisement):
            self._handle_advertisement(lpdu)
        elif isinstance(lpdu, AddressResolution):
            # direct connections are not accepted (Clause AB.3.3)
            await self._nak(header, ErrorCode.optionalFunctionalityNotSupported)
        else:
            # Connect-Request, Address-Resolution-ACK and proprietary messages
            # are not expected, dropping them is a local matter (AB.2.16)
            if _debug:
                SCHubConnector._debug("    - unhandled: %r", lpdu)

    async def _validate(self, lpdu: LPDU, header: RawHeader, leftover: int) -> bool:
        """Check a decoded message, reject it and return False when it is not
        acceptable (Clauses AB.3.1.4 and AB.3.1.5)."""
        function = lpdu.bvlcFunction
        if lpdu.bvlcControlFlags & 0xF0:
            error_code, reason = ErrorCode.parameterOutOfRange, "reserved control flags"
        elif lpdu.bvlcDataOptions and function != LPCI.encapsulatedNPDU:
            error_code, reason = (
                ErrorCode.parameterOutOfRange,
                "unexpected data options",
            )
        elif (function in CONNECTION_FUNCTIONS) and (
            (lpdu.bvlcOriginatingVirtualAddress is not None)
            or (lpdu.bvlcDestinationVirtualAddress is not None)
        ):
            error_code, reason = ErrorCode.parameterOutOfRange, "unexpected VMAC"
        elif leftover:
            error_code, reason = ErrorCode.unexpectedData, f"{leftover} extra octets"
        elif (function == LPCI.encapsulatedNPDU) and (not lpdu.pduData):
            error_code, reason = ErrorCode.payloadExpected, "no NPDU"
        elif isinstance(lpdu, Advertisement) and (
            (lpdu.hub_connection_status > 2) or (lpdu.accept_direct_connections > 1)
        ):
            error_code, reason = ErrorCode.parameterOutOfRange, "advertisement value"
        else:
            # no destination options are supported, those that must be
            # understood make the message unusable, the BVLL entity checks
            # Encapsulated-NPDU messages itself (Clause AB.3.1.4)
            if function != LPCI.encapsulatedNPDU:
                for option in lpdu.bvlcDestinationOptions:
                    if option.must_understand:
                        await self._reject(
                            header,
                            ErrorCode.headerNotUnderstood,
                            f"header option type {option.option_type}",
                            option.header_marker,
                        )
                        return False
            return True

        await self._reject(header, error_code, reason)
        return False

    async def _reject(
        self,
        header: RawHeader,
        error_code: int,
        reason: str,
        error_header_marker: int = 0,
    ) -> None:
        """Discard a message that is in error and answer it with a NAK when
        that is allowed (Clause AB.3.1.5)."""
        SCHubConnector._warning(
            "BVLC message %d (function %d) discarded, %s: %s",
            header.message_id,
            header.function,
            ErrorCode(error_code),
            reason,
        )
        await self._nak(header, error_code, error_header_marker)

    async def _nak(
        self, header: RawHeader, error_code: int, error_header_marker: int = 0
    ) -> None:
        """Send a BVLC-Result NAK, but never for a broadcast, a response
        message, or when the originating node cannot be determined (Clauses
        AB.2, AB.3.1.1 and AB.3.1.2)."""
        if (
            (header.function in RESPONSE_FUNCTIONS)
            or (header.is_broadcast is not False)
            or (not header.addressable)
        ):
            return

        nak = Result(
            result_function=header.function,
            result_code=0x01,
            error_header_marker=error_header_marker,
            error_class=ErrorClass.communication,
            error_code=error_code,
        )
        nak.bvlcMessageID = header.message_id
        if header.origin is not None:
            nak.bvlcDestinationVirtualAddress = VirtualAddress(header.origin)
        if _debug:
            SCHubConnector._debug("    - nak: %r", nak)
        await self._send(nak)

    async def _forward_npdu(self, data: bytes) -> None:
        """Pass a valid Encapsulated-NPDU up the stack once the connection is
        established.  A failure above this layer is reported and does not end
        the hub connection."""
        if self._state != HubConnectorState.CONNECTED:
            if _debug:
                SCHubConnector._debug("    - not connected, NPDU dropped")
            return

        try:
            await self.response(PDU(bytes(data)))
        except DecodingError as err:
            SCHubConnector._warning("NPDU discarded: %r", err)
        except Exception:
            SCHubConnector._exception("NPDU processing failed")

    async def _handle_connect_accept(self, lpdu: ConnectAccept) -> None:
        if self._state != HubConnectorState.AWAITING_ACCEPT:
            return
        if _debug:
            SCHubConnector._debug("_handle_connect_accept %r", lpdu)

        self._cancel_timer("connect_wait")

        # remember the hub's identity (informational, Clause AB.6) and its
        # capabilities for the lifetime of the connection (Clause AB.2.3.1.2)
        self.peer_vmac = SecureConnectAddress(lpdu.vmac_address.addrAddr)
        self.peer_uuid = lpdu.device_uuid
        self.peer_capabilities = None
        for option in lpdu.bvlcDestinationOptions:
            if isinstance(option, HelloHeaderOption):
                self.peer_capabilities = option.capabilities

        self._state = HubConnectorState.CONNECTED
        self.connected.set()
        self._restart_heartbeat()

        # report whether we are on the primary or failover hub
        self._set_connector_state(
            HUB_CONNECTOR_CONNECTED_PRIMARY
            if self._uri_index == 0
            else HUB_CONNECTOR_CONNECTED_FAILOVER
        )

        # keep trying to get back to the primary hub (Clause AB.5.2)
        if self._uri_index != 0 and self._run_task is not None:
            self._primary_task = asyncio.ensure_future(self._retry_primary())

    async def _handle_result(self, lpdu: Result) -> None:
        """Only a NAK of the Connect-Request or the Disconnect-Request ends the
        connection (Clause AB.6.2.2), any other result is for a message that
        is not tracked here and is logged (Clause AB.3.1.1)."""
        if _debug:
            SCHubConnector._debug("_handle_result %r", lpdu)

        if lpdu.result_code == 0x00:
            return

        if (
            (self._state == HubConnectorState.AWAITING_ACCEPT)
            and (lpdu.result_function == LPCI.connectRequest)
            and (lpdu.bvlcOriginatingVirtualAddress is None)
        ):
            # a duplicate VMAC was detected: choose a new Random-48 VMAC and
            # reconnect
            if lpdu.error_code == ErrorCode.nodeDuplicateVmac:
                self.vmac = SecureConnectAddress.random()
                SCHubConnector._warning("duplicate VMAC, regenerated %r", self.vmac)
                if self.on_vmac_change is not None:
                    self.on_vmac_change(self.vmac)
            else:
                SCHubConnector._warning(
                    "Connect-Request rejected: %s", ErrorCode(lpdu.error_code)
                )
            await self._close_connection()

        elif self._state == HubConnectorState.DISCONNECTING:
            if self._disconnect_ack is not None:
                self._disconnect_ack.set()
            await self._close_connection()

        else:
            origin = lpdu.bvlcOriginatingVirtualAddress
            SCHubConnector._warning(
                "BVLC-Result NAK for message %d (function %d) from %s: %s %s",
                lpdu.bvlcMessageID,
                lpdu.result_function,
                "the hub" if origin is None else SecureConnectAddress(origin.addrAddr),
                ErrorCode(lpdu.error_code),
                lpdu.error_details,
            )

    async def _handle_heartbeat_request(self, lpdu: HeartbeatRequest) -> None:
        # the hub function tests a connection with a Heartbeat-Request before
        # it terminates it (Clause AB.5.3.1)
        ack = HeartbeatACK()
        ack.bvlcMessageID = lpdu.bvlcMessageID
        await self._send(ack)

    async def _handle_disconnect_request(self, lpdu: DisconnectRequest) -> None:
        if _debug:
            SCHubConnector._debug("_handle_disconnect_request")
        ack = DisconnectACK()
        ack.bvlcMessageID = lpdu.bvlcMessageID
        await self._send(ack)
        await self._close_connection()

    async def _handle_disconnect_ack(self, lpdu: DisconnectACK) -> None:
        if self._state == HubConnectorState.DISCONNECTING:
            if self._disconnect_ack is not None:
                self._disconnect_ack.set()
            await self._close_connection()

    async def _handle_advertisement_solicitation(
        self, lpdu: AdvertisementSolicitation
    ) -> None:
        """Answer with an Advertisement.  It is not a response message, so it
        has its own Message ID, and it goes to the soliciting node (Clauses
        AB.3.1.2, AB.3.1.3 and AB.3.2)."""
        if self._state != HubConnectorState.CONNECTED:
            return

        advertisement = Advertisement(
            hub_connection_status=self._connector_state_code,
            accept_direct_connections=0,
            maximum_bvlc_length=self.maximum_bvlc_length,
            maximum_npdu_length=self.maximum_npdu_length,
        )
        advertisement.bvlcMessageID = self._next_message_id()
        advertisement.bvlcDestinationVirtualAddress = lpdu.bvlcOriginatingVirtualAddress
        if _debug:
            SCHubConnector._debug("    - advertisement: %r", advertisement)
        await self._send(advertisement)

    def _handle_advertisement(self, lpdu: Advertisement) -> None:
        """Keep the status the node advertised (Clause AB.3.2)."""
        origin = lpdu.bvlcOriginatingVirtualAddress
        key = None if origin is None else SecureConnectAddress(origin.addrAddr)
        self.peer_advertisements[key] = lpdu

    #
    #   heartbeats (Clause AB.6.3)
    #

    def _restart_heartbeat(self) -> None:
        if self._state != HubConnectorState.CONNECTED:
            return
        self._start_timer("heartbeat", self.heartbeat_timeout, self._fsm_heartbeat)

    async def _fsm_heartbeat(self) -> None:
        """Nothing was received for the heartbeat timeout, send a
        Heartbeat-Request.  The next message received restarts the heartbeat
        timer, and the Heartbeat-ACK has to arrive within the heartbeat
        timeout or the connection is presumed dead."""
        if self._state != HubConnectorState.CONNECTED:
            return
        if _debug:
            SCHubConnector._debug("_fsm_heartbeat")
        request = HeartbeatRequest()
        request.bvlcMessageID = self._next_message_id()
        await self._send(request)
        if "heartbeat_ack" not in self._timers:
            self._start_timer(
                "heartbeat_ack",
                self.heartbeat_timeout,
                self._fsm_heartbeat_ack_timeout,
            )

    async def _fsm_heartbeat_ack_timeout(self) -> None:
        """No Heartbeat-ACK, start the 'Local disconnection' procedure, the run
        loop reconnects (Clauses AB.6.2.2 and AB.6.3)."""
        if self._state != HubConnectorState.CONNECTED:
            return
        SCHubConnector._warning("no Heartbeat-ACK from the hub, disconnecting")
        await self._disconnect()

    #
    #   connection teardown
    #

    def _set_connector_state(self, code: int) -> None:
        """Report the hub connector state (BACnetSCHubConnectorState) to an
        observer, e.g. the Network Port object, when it changes."""
        if code == self._connector_state_code:
            return
        self._connector_state_code = code
        if self.on_connector_state_change is not None:
            try:
                self.on_connector_state_change(code)
            except Exception as err:
                SCHubConnector._warning("connector state callback failed: %r", err)

    async def _disconnect(self) -> None:
        """Send a Disconnect-Request and wait for the Disconnect-ACK, at most
        the disconnect wait timeout, then close the connection (Clause
        AB.6.2)."""
        if _debug:
            SCHubConnector._debug("_disconnect")

        # the run loop may move on to a new connection while this waits
        conn = self._conn

        if self._state == HubConnectorState.CONNECTED and conn is not None:
            self._state = HubConnectorState.DISCONNECTING
            self._disconnect_ack = asyncio.Event()

            request = DisconnectRequest()
            request.bvlcMessageID = self._next_message_id()
            try:
                await self._send(request)
                await asyncio.wait_for(
                    self._disconnect_ack.wait(), self.disconnect_wait_timeout
                )
            except asyncio.TimeoutError:
                if _debug:
                    SCHubConnector._debug("    - no Disconnect-ACK")
            except Exception as err:
                if _debug:
                    SCHubConnector._debug("    - disconnect failed: %r", err)
            finally:
                self._disconnect_ack = None

        if self._conn is conn:
            await self._close_connection()

    async def _retry_primary(self) -> None:
        """While connected to the failover hub, keep trying to connect to the
        primary hub respecting the reconnect timeout.  When the WebSocket
        connection succeeds, disconnect from the failover hub and hand the
        new connection to the run loop (Clause AB.5.2)."""
        if _debug:
            SCHubConnector._debug("_retry_primary")

        delay = self.minimum_reconnect_time
        while (
            not self._closing
            and self._state == HubConnectorState.CONNECTED
            and self._uri_index != 0
        ):
            await asyncio.sleep(delay)
            if self._closing or self._state != HubConnectorState.CONNECTED:
                break
            try:
                conn = await self._connect(self._uris[0])
            except Exception as err:
                if _debug:
                    SCHubConnector._debug("    - primary still unavailable: %r", err)
                delay = min(delay * 2, self.maximum_reconnect_time)
                continue

            # primary is back, drop the failover hub connection
            if _debug:
                SCHubConnector._debug("    - primary hub reachable")
            self._primary_conn = conn
            self._primary_task = None
            await self._disconnect()
            break

    async def _close_connection(self) -> None:
        """Close the active WebSocket connection (if any) and return to IDLE."""
        if _debug:
            SCHubConnector._debug("_close_connection")

        # stop retrying the primary hub, unless this is that task
        primary_task = self._primary_task
        self._primary_task = None
        if (primary_task is not None) and (primary_task is not asyncio.current_task()):
            primary_task.cancel()

        self._cancel_all_timers()
        self._state = HubConnectorState.IDLE
        self.connected.clear()
        self.peer_vmac = None
        self.peer_uuid = None
        self.peer_capabilities = None
        self._set_connector_state(HUB_CONNECTOR_NO_CONNECTION)

        conn = self._conn
        self._conn = None
        if conn is not None:
            try:
                await conn.close()
            except Exception:
                pass

    #
    #   WebSocket transport
    #

    async def _connect(self, uri: str) -> Any:
        """Open a secure WebSocket connection to the hub.  Overridable for
        testing."""
        if _debug:
            SCHubConnector._debug("_connect %r", uri)

        # BACnet/SC only permits TLS-secured connections with mutual
        # authentication, the websockets default context has neither the
        # operational certificate nor the issuers (Clauses AB.7.2, AB.7.4)
        require_wss(uri)
        if self.ssl_context is None:
            raise ValueError("BACnet/SC requires an SSL context with credentials")

        conn = await websockets.connect(
            uri,
            subprotocols=[websockets.Subprotocol(HUB_SUBPROTOCOL)],
            ssl=self.ssl_context,
            # the BACnet heartbeat keeps the connection alive, Ping and Pong
            # are optional and not relied on (Clauses AB.6.3, AB.7.1)
            ping_interval=None,
            # BVLC messages are sent as they are (Clause AB.7.3)
            compression=None,
            max_size=max(self.maximum_bvlc_length, WEBSOCKET_MAX_MESSAGE_SIZE),
        )

        # websockets rejects a different subprotocol but not a missing one,
        # the hub must have selected it (Clauses AB.5.4, AB.7.1)
        if conn.subprotocol != HUB_SUBPROTOCOL:
            await conn.close(code=WEBSOCKET_CLOSE_PROTOCOL_ERROR)
            raise websockets.exceptions.NegotiationError(
                f"hub did not select the {HUB_SUBPROTOCOL!r} subprotocol"
            )

        # the hub certificate must be directly signed by a configured
        # issuer (Clause AB.7.4 (d))
        try:
            check_directly_signed(
                conn.transport.get_extra_info("ssl_object"), self.ssl_context
            )
        except Exception:
            await conn.close(code=WEBSOCKET_CLOSE_POLICY_VIOLATION)
            raise

        return conn

    def _current_uri(self) -> str:
        return self._uris[self._uri_index % len(self._uris)]

    def _advance_uri(self) -> None:
        self._uri_index = (self._uri_index + 1) % len(self._uris)

    def start(self) -> None:
        """Start maintaining the hub connection."""
        if _debug:
            SCHubConnector._debug("start")
        if self._run_task is None:
            self._closing = False
            self._run_task = asyncio.ensure_future(self._run())

    async def _run(self) -> None:
        """Establish and maintain the hub connection.  The primary hub is
        tried first, then the failover hub (if configured), then back to the
        primary after the reconnect timeout, which increases between
        unsuccessful attempts up to the maximum (Clauses AB.5.2, AB.6.1)."""
        backoff = self.minimum_reconnect_time
        self._uri_index = 0
        while not self._closing:
            # a connection to the primary hub made while on the failover hub
            conn = self._primary_conn
            self._primary_conn = None
            if conn is not None:
                self._uri_index = 0
            else:
                uri = self._current_uri()
                self._state = HubConnectorState.AWAITING_WEBSOCKET
                try:
                    conn = await self._connect(uri)
                except asyncio.CancelledError:
                    raise
                except Exception as err:
                    SCHubConnector._warning("connect to %s failed: %r", uri, err)
                    self._state = HubConnectorState.IDLE
                    if not await self._next_attempt(established=False, backoff=backoff):
                        backoff = min(backoff * 2, self.maximum_reconnect_time)
                    continue

            established = await self._session(conn)
            if established:
                backoff = self.minimum_reconnect_time
            if not await self._next_attempt(established=established, backoff=backoff):
                backoff = min(backoff * 2, self.maximum_reconnect_time)

    async def _session(self, conn: Any) -> bool:
        """Run the BACnet/SC connection over an established WebSocket
        connection until it ends, return True if it was accepted."""
        self._conn = conn
        established = False
        try:
            await self._fsm_ws_established()
            async for message in conn:
                # only binary frames carry BVLC messages (Clause AB.7.5.3)
                if isinstance(message, str):
                    SCHubConnector._warning("text frame received, closing")
                    await conn.close(code=WEBSOCKET_CLOSE_DATA_NOT_ACCEPTED)
                    break
                await self._fsm_message(message)
                if self._state == HubConnectorState.CONNECTED:
                    established = True
        except asyncio.CancelledError:
            raise
        except Exception as err:
            if _debug:
                SCHubConnector._debug("    - connection ended: %r", err)
        finally:
            await self._close_connection()

        return established

    async def _next_attempt(self, *, established: bool, backoff: float) -> bool:
        """Pick the hub for the next attempt and wait as needed.  Returns True
        if the attempt is immediate, i.e. the back-off was not used."""
        if self._closing:
            return True

        # primary is back, use it right away
        if self._primary_conn is not None:
            return True

        # a lost connection is retried on the primary hub first
        if established:
            self._uri_index = 0
            await asyncio.sleep(self.minimum_reconnect_time)
            return True

        # primary failed, try the failover hub right away
        if self._uri_index == 0 and len(self._uris) > 1:
            self._uri_index = 1
            return True

        # both failed (or no failover), wait and start over with the primary
        self._uri_index = 0
        await asyncio.sleep(backoff)
        return False

    async def close(self) -> None:
        """Gracefully disconnect and stop maintaining the connection."""
        if _debug:
            SCHubConnector._debug("close")

        self._closing = True

        # graceful disconnect, waits for the Disconnect-ACK
        await self._disconnect()

        # a connection to the primary hub that was not used yet
        if self._primary_conn is not None:
            conn, self._primary_conn = self._primary_conn, None
            try:
                await conn.close()
            except Exception:
                pass

        if self._run_task is not None:
            self._run_task.cancel()
            self._run_task = None
