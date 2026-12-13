"""
IPv4
"""

import os
import sys
import asyncio
import functools
import socket
from typing import Any, Callable, Optional, List, Tuple, Union, cast

from ..debugging import ModuleLogger, bacpypes_debugging
from ..settings import settings

from ..comm import Server
from ..pdu import LocalStation, LocalBroadcast, IPv4Address, PDU


# some debugging
_debug = 0
_log = ModuleLogger(globals())


@bacpypes_debugging
class IPv4DatagramProtocol(asyncio.DatagramProtocol):
    _debug: Callable[..., None]

    server: "IPv4DatagramServer"
    destination: Union[IPv4Address, LocalBroadcast, None]

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        if _debug:
            IPv4DatagramProtocol._debug("connection_made %r", transport)

        # get the 'name' of the socket when it was bound which is useful
        # for ephemeral sockets used by applications running as a foreign device
        socket = transport.get_extra_info("socket")
        if _debug:
            IPv4DatagramProtocol._debug("    - socket: %r", socket)
        if socket is not None:
            socket_name = socket.getsockname()
            if _debug:
                IPv4DatagramProtocol._debug("    - socket_name: %r", socket_name)
            self.destination = IPv4Address(socket_name)
        else:
            self.destination = None

    def datagram_received(self, data: bytes, addr: Tuple[str, int]) -> None:
        if _debug:
            IPv4DatagramProtocol._debug("datagram_received %r %r", data, addr)

        pdu = PDU(data, source=IPv4Address(addr), destination=self.destination)
        asyncio.ensure_future(self.server.confirmation(pdu))

    def error_received(self, exc: Exception) -> None:
        if _debug:
            IPv4DatagramProtocol._debug("error_received %r", exc)

    def connection_lost(self, exc: Optional[Exception]) -> None:
        if _debug:
            IPv4DatagramProtocol._debug("connection_lost %r", exc)


@bacpypes_debugging
class IPv4DatagramServer(Server[PDU]):
    _debug: Callable[..., None]
    _exception: Callable[..., None]
    _transport_tasks: List[Any]
    _local_transport_ready: asyncio.Event
    _endpoint_error: Optional[BaseException]
    _shared_broadcast_transport: bool

    reuse_port: bool
    retry_interval: float
    retry_count: int

    local_address: Tuple[str, int]
    local_transport: Optional[asyncio.DatagramTransport]
    local_protocol: Optional[IPv4DatagramProtocol]
    broadcast_address: Optional[Tuple[str, int]]
    broadcast_transport: Optional[asyncio.DatagramTransport]
    broadcast_protocol: Optional[IPv4DatagramProtocol]

    def __init__(
        self,
        address: IPv4Address,
        no_broadcast: bool = False,
        bind_socket: Optional[socket.socket] = None,
        *,
        bind_broadcast_socket: Optional[socket.socket] = None,
        reuse_port: Optional[bool] = None,
        retry_interval: Optional[float] = None,
        retry_count: Optional[int] = None,
    ) -> None:
        """
        Create the UDP endpoint(s) for an address.  The sockets are bound
        by tasks that keep retrying when the bind fails, for example the
        interface is not up yet or the port is still in use.  The
        `reuse_port`, `retry_interval`, and `retry_count` parameters
        default to the `reuse_port`, `endpoint_retry_interval`, and
        `endpoint_retry_count` settings; a `retry_count` of zero means
        keep trying.  Use `await server.ready()` to wait for the sockets,
        it raises the OSError when the retries have been exhausted.

        A `bind_socket` provided by the application is used as-is for
        unicast traffic only: there is no broadcast endpoint, so the
        application does not send or receive local broadcasts.  To have
        broadcasts as well, also provide a `bind_broadcast_socket` (bound
        to the broadcast address), it is used as-is for the broadcast
        endpoint and the subnet broadcast address of `address` is used for
        sending.  Neither socket is retried.
        """
        if _debug:
            IPv4DatagramServer._debug(
                "__init__ %r no_broadcast=%r bind_socket=%r bind_broadcast_socket=%r",
                address,
                no_broadcast,
                bind_socket,
                bind_broadcast_socket,
            )

        # a broadcast socket only goes with a unicast socket and a subnet
        if bind_broadcast_socket is not None:
            if bind_socket is None:
                raise ValueError("bind_broadcast_socket requires bind_socket")
            if bind_broadcast_socket is bind_socket:
                raise ValueError(
                    "bind_broadcast_socket must be a different socket than bind_socket"
                )
            if no_broadcast:
                raise ValueError("bind_broadcast_socket conflicts with no_broadcast")
            if address.addrBroadcastTuple == address.addrTuple:
                raise ValueError(
                    "bind_broadcast_socket requires an address with a subnet mask"
                )

        # socket binding options
        self.reuse_port = (
            settings.reuse_port if reuse_port is None else reuse_port
        ) and ("nt" not in os.name)
        self.retry_interval = (
            settings.endpoint_retry_interval
            if retry_interval is None
            else retry_interval
        )
        self.retry_count = (
            settings.endpoint_retry_count if retry_count is None else retry_count
        )
        if _debug:
            IPv4DatagramServer._debug(
                "    - reuse_port, retry_interval, retry_count: %r, %r, %r",
                self.reuse_port,
                self.retry_interval,
                self.retry_count,
            )
        self._endpoint_error = None

        # grab the loop to create tasks and endpoints
        loop: asyncio.events.AbstractEventLoop = asyncio.get_running_loop()

        # save the address
        self.local_address = address.addrTuple
        if _debug:
            IPv4DatagramServer._debug("    - local_address: %r", self.local_address)

        # initialized in set_local_transport_protocol callback
        self.local_transport = None
        self.local_protocol = None

        # initialized in set_broadcast_transport_protocol callback
        self.broadcast_address = None
        self.broadcast_transport = None
        self.broadcast_protocol = None

        # no broadcast if this is an ephemeral port
        if self.local_address[1] == 0 and bind_broadcast_socket is None:
            no_broadcast = True

        # a socket provided by the application is unicast only, broadcasts
        # need their own socket and one socket cannot back two transports
        if bind_socket is not None and bind_broadcast_socket is None:
            no_broadcast = True

        # Windows delivers broadcasts to the unicast socket, so it is also the
        # broadcast transport, unless the application provided the socket(s)
        self._shared_broadcast_transport = ("nt" in os.name) and (bind_socket is None)

        # Linux needs a separate broadcast endpoint, Windows takes care of it,
        # and an application provided broadcast socket is always used
        need_broadcast_endpoint = (bind_broadcast_socket is not None) or (
            (not no_broadcast)
            and (address.addrBroadcastTuple != address.addrTuple)
            and ("nt" not in os.name)
        )

        # The unicast socket is exclusive unless reuse_port is set so a port
        # that is already in use is an error rather than silently sharing
        # (and splitting) the unicast traffic with another process.  A
        # wildcard ('0.0.0.0') socket conflicts with the broadcast socket
        # unless both have SO_REUSEPORT, so it is always shared in that case.
        local_reuse_port = self.reuse_port or (
            need_broadcast_endpoint and self.local_address[0] == "0.0.0.0"
        )

        # easy call to create a local endpoint
        local_endpoint_task = loop.create_task(
            self.retrying_create_datagram_endpoint(
                loop,
                address.addrTuple,
                bind_socket=bind_socket,
                reuse_port=local_reuse_port,
            )  # type: ignore[arg-type]
        )
        if _debug:
            IPv4DatagramServer._debug(
                "    - local_endpoint_task: %r", local_endpoint_task
            )
        local_endpoint_task.add_done_callback(
            functools.partial(self.set_local_transport_protocol, address)
        )

        # keep a list of things that need to complete before sending stuff
        self._transport_tasks = [local_endpoint_task]
        self._local_transport_ready = asyncio.Event()

        # see if we need a broadcast listener
        if no_broadcast or (address.addrBroadcastTuple == address.addrTuple):
            pass
        else:
            self.broadcast_address = address.addrBroadcastTuple
            if _debug:
                IPv4DatagramServer._debug(
                    "    - broadcast_address: %r", self.broadcast_address
                )

            # Windows takes care of the broadcast, but Linux needs a broadcast
            # endpoint.  Every socket sharing a port gets a copy of a broadcast
            # so it is always shared, which allows multiple stacks on the
            # same subnet (like a multi-homed host).
            if need_broadcast_endpoint:
                broadcast_endpoint_task = loop.create_task(
                    self.retrying_create_datagram_endpoint(
                        loop,
                        address.addrBroadcastTuple,
                        bind_socket=bind_broadcast_socket,
                        reuse_port=True,
                    )
                )
                if _debug:
                    IPv4DatagramServer._debug(
                        "    - broadcast_endpoint_task: %r", broadcast_endpoint_task
                    )
                broadcast_endpoint_task.add_done_callback(
                    functools.partial(self.set_broadcast_transport_protocol, address)
                )
                self._transport_tasks.append(broadcast_endpoint_task)

    async def retrying_create_datagram_endpoint(
        self,
        loop: asyncio.events.AbstractEventLoop,
        addrTuple: Tuple[str, int],
        bind_socket: Optional[socket.socket] = None,
        reuse_port: bool = False,
    ):
        """
        Repeat attempts to create datagram endpoint, sometimes during boot
        the interface isn't ready or the port is still in use by another
        process.  Contributed by PretentiousPotatoPeeler.

        The first failure is reported on stderr; after `retry_count` failed
        attempts (if it is not zero) the OSError is raised.  A socket that
        was provided by the application is not retried.
        """

        # Factory that wires .server on the protocol BEFORE the socket can
        # deliver anything. create_datagram_endpoint calls this, then calls
        # connection_made, then returns — so the first datagram_received
        # always sees a fully-initialised protocol. Setting .server in the
        # done_callback (set_local_transport_protocol) instead leaves a race
        # window: any datagram arriving between the endpoint going live and
        # the callback firing crashes with AttributeError on self.server.
        def protocol_factory() -> "IPv4DatagramProtocol":
            protocol = IPv4DatagramProtocol()
            protocol.server = self
            return protocol

        if bind_socket:
            return await loop.create_datagram_endpoint(
                protocol_factory, sock=bind_socket
            )

        # Windows does not support SO_REUSEPORT
        if "nt" in os.name:
            reuse_port = False

        attempt = 0
        while True:
            try:
                return await loop.create_datagram_endpoint(
                    protocol_factory,
                    local_addr=addrTuple,
                    allow_broadcast=True,
                    reuse_port=reuse_port,
                )
            except OSError as err:
                attempt += 1
                if _debug:
                    IPv4DatagramServer._debug(
                        "    - could not create datagram endpoint %r (%d): %r",
                        addrTuple,
                        attempt,
                        err,
                    )
                giving_up = self.retry_count and (attempt >= self.retry_count)
                if giving_up:
                    sys.stderr.write(
                        f"bacpypes3: cannot bind UDP {addrTuple[0]}:{addrTuple[1]}:"
                        f" {err}, giving up after {attempt} attempt(s)\n"
                    )
                    raise
                if attempt == 1:
                    sys.stderr.write(
                        f"bacpypes3: cannot bind UDP {addrTuple[0]}:{addrTuple[1]}:"
                        f" {err}, retrying every {self.retry_interval}s\n"
                    )
                await asyncio.sleep(self.retry_interval)

    async def ready(self) -> None:
        """
        Wait for the socket(s) to be bound.  If binding failed (the retry
        count was exhausted) the OSError is raised, every time.  With a retry
        count of zero the binds are retried forever and this keeps waiting.
        """
        if self._transport_tasks:
            if _debug:
                IPv4DatagramServer._debug(
                    "ready, waiting for tasks: %r", self._transport_tasks
                )
            await asyncio.gather(*self._transport_tasks)
            self._transport_tasks = []

    def set_local_transport_protocol(self, address, task):
        if _debug:
            IPv4DatagramServer._debug(
                "set_local_transport_protocol %r, %r", address, task
            )

        # closed before it finished, or the retries were exhausted, in which
        # case the exception is raised by ready()
        if task.cancelled():
            return
        if task.exception() is not None:
            self._endpoint_error = task.exception()
            return

        # get the results of creating the datagram endpoint
        transport, protocol = task.result()
        if _debug:
            IPv4DatagramServer._debug(
                "    - transport, protocol: %r, %r", transport, protocol
            )

        # make these the correct type
        self.local_transport = cast(asyncio.DatagramTransport, transport)
        self.local_protocol = cast(IPv4DatagramProtocol, protocol)

        # tell the protocol instance created that it should talk back to us
        self.local_protocol.server = self
        # self.local_protocol.destination = address

        # Windows will use the same transport and protocol for broadcasts
        if self._shared_broadcast_transport:
            # make these the correct type
            self.broadcast_transport = cast(asyncio.DatagramTransport, transport)
            self.broadcast_protocol = cast(IPv4DatagramProtocol, protocol)

            # tell the protocol instance created that it should talk back to us
            self.broadcast_protocol.server = self
            self.broadcast_protocol.destination = LocalBroadcast()

        # ready now
        self._local_transport_ready.set()

    def set_broadcast_transport_protocol(self, address, task):
        if _debug:
            IPv4DatagramServer._debug(
                "set_broadcast_transport_protocol %r, %r", address, task
            )

        # closed before it finished, or the retries were exhausted, in which
        # case the exception is raised by ready()
        if task.cancelled():
            return
        if task.exception() is not None:
            self._endpoint_error = task.exception()
            return

        # get the results of creating the datagram endpoint
        transport, protocol = task.result()
        if _debug:
            IPv4DatagramServer._debug(
                "    - transport, protocol: %r, %r", transport, protocol
            )

        # make these the correct type
        self.broadcast_transport = cast(asyncio.DatagramTransport, transport)
        self.broadcast_protocol = cast(IPv4DatagramProtocol, protocol)

        # tell the protocol instance created that it should talk back to us
        self.broadcast_protocol.server = self

        # incoming packets on this transport were sent as a local broadcast
        self.broadcast_protocol.destination = LocalBroadcast()

    async def indication(self, pdu: PDU) -> None:
        if _debug:
            IPv4DatagramServer._debug("indication %r", pdu)

        # wait for set_local_transport_protocol to have been called
        await self.ready()

        # downstream packets can have a specific or local broadcast address
        if isinstance(pdu.pduDestination, LocalStation):
            pdu_destination = IPv4Address(pdu.pduDestination).addrTuple
        elif isinstance(pdu.pduDestination, LocalBroadcast):
            if not self.broadcast_address:
                raise RuntimeError("no broadcast")
            pdu_destination = self.broadcast_address
        elif isinstance(pdu.pduDestination, IPv4Address):
            pdu_destination = pdu.pduDestination.addrTuple
        else:
            raise ValueError(f"invalid destination: {pdu.pduDestination}")
        if _debug:
            IPv4DatagramServer._debug("    - pdu_destination: %r", pdu_destination)

        # wait for the local transport to be ready, in some cases it might not be
        # even when there are no transport tasks which should have already completed
        if not self._local_transport_ready.is_set():
            if _debug:
                IPv4DatagramServer._debug("    - waiting for local transport")
        await self._local_transport_ready.wait()

        # Self-addressed unicast: short-circuit up-stack instead of going on
        # the wire. Two shapes count as self-addressed on our port:
        #   1. an exact match on the bound (host, port), and
        #   2. any 127.x.x.x on our port
        # Broadcast destinations (LocalBroadcast) stay on the wire.
        is_self = pdu_destination == self.local_address or (
            pdu_destination[0].startswith("127.")
            and pdu_destination[1] == self.local_address[1]
        )
        if is_self and not isinstance(pdu.pduDestination, LocalBroadcast):
            loopback_pdu = PDU(
                pdu.pduData,
                source=pdu.pduDestination,
                destination=pdu.pduSource,
            )
            if _debug:
                IPv4DatagramServer._debug(
                    "    - self-addressed, loopback: %r", loopback_pdu
                )
            try:
                await self.response(loopback_pdu)
            except Exception as err:
                if _debug:
                    IPv4DatagramServer._debug(
                        "    - error processing loopback PDU: %r", err
                    )
                IPv4DatagramServer._exception("error processing loopback PDU: %r", err)
            return

        # send it along
        self.local_transport.sendto(pdu.pduData, pdu_destination)

    async def confirmation(self, pdu: PDU) -> None:
        if _debug:
            IPv4DatagramServer._debug("confirmation %r", pdu)

        assert isinstance(pdu.pduSource, IPv4Address)
        if pdu.pduSource.addrTuple == self.local_address:
            if _debug:
                IPv4DatagramServer._debug("    - broadcast/reflected")
            return

        # up the stack it goes
        try:
            await self.response(pdu)
        except Exception as err:
            if _debug:
                IPv4DatagramServer._debug("    - error processing PDU: %r", err)
            IPv4DatagramServer._exception("error processing incoming PDU: %r", err)

    def close(self) -> None:
        if _debug:
            IPv4DatagramServer._debug("close")

        # stop trying to create endpoints
        for task in self._transport_tasks:
            if not task.done():
                task.cancel()

        # close the transport(s)
        if self.local_transport:
            self.local_transport.close()
        if self.broadcast_transport:
            self.broadcast_transport.close()
