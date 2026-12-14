"""
IPv6
"""

import os
import sys
import asyncio
import socket
import struct
import functools

from typing import Any, Callable, List, Tuple, Optional, cast

from ..debugging import ModuleLogger, bacpypes_debugging
from ..settings import settings

from ..comm import Server
from ..pdu import LocalBroadcast, IPv6Address, IPv6LinkLocalMulticastAddress, PDU

# some debugging
_debug = 0
_log = ModuleLogger(globals())


@bacpypes_debugging
class IPv6DatagramProtocol(asyncio.DatagramProtocol):
    _debug: Callable[..., None]

    server: "IPv6DatagramServer"

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        if _debug:
            IPv6DatagramProtocol._debug("connection_made %r", transport)

    def datagram_received(self, data: bytes, addr: Tuple[str, int]) -> None:
        if _debug:
            IPv6DatagramProtocol._debug("datagram_received %r %r", data, addr)

        pdu = PDU(data, source=IPv6Address(addr))
        asyncio.ensure_future(self.server.confirmation(pdu))

    def error_received(self, exc: Exception) -> None:
        if _debug:
            IPv6DatagramProtocol._debug("error_received %r", exc)

    def connection_lost(self, exc: Optional[Exception]) -> None:
        if _debug:
            IPv6DatagramProtocol._debug("connection_lost %r", exc)


@bacpypes_debugging
class IPv6DatagramServer(Server[PDU]):
    _debug: Callable[..., None]
    _exception: Callable[..., None]
    _transport_tasks: List[Any]
    _endpoint_error: Optional[BaseException]

    reuse_port: bool
    retry_interval: float
    retry_count: int

    interface_index: int
    local_address: Tuple[str, int, int, int]
    transport: Optional[asyncio.DatagramTransport]
    protocol: Optional[IPv6DatagramProtocol]

    def __init__(
        self,
        address: IPv6Address,
        bind_socket: Optional[socket.socket] = None,
        *,
        reuse_port: Optional[bool] = None,
        retry_interval: Optional[float] = None,
        retry_count: Optional[int] = None,
    ) -> None:
        """
        Create the UDP endpoint for an address.  The socket is bound by a
        task that keeps retrying when the bind fails, for example the
        interface is not up yet or the port is still in use.  The
        `reuse_port`, `retry_interval`, and `retry_count` parameters
        default to the `reuse_port`, `endpoint_retry_interval`, and
        `endpoint_retry_count` settings; a `retry_count` of zero means
        keep trying.  Use `await server.ready()` to wait for the socket,
        it raises the OSError when the retries have been exhausted.

        A `bind_socket` provided by the application is used as-is: it is
        not retried, and joining the multicast group(s) is up to the
        application.
        """
        if _debug:
            IPv6DatagramServer._debug("__init__ %r", address)

        # socket binding options, the unicast and multicast traffic share
        # one socket so it is exclusive unless reuse_port is set
        self.reuse_port = (
            (settings.reuse_port if reuse_port is None else reuse_port)
            and ("nt" not in os.name)
            and hasattr(socket, "SO_REUSEPORT")
        )
        self.retry_interval = (
            settings.endpoint_retry_interval
            if retry_interval is None
            else retry_interval
        )
        self.retry_count = (
            settings.endpoint_retry_count if retry_count is None else retry_count
        )
        if _debug:
            IPv6DatagramServer._debug(
                "    - reuse_port, retry_interval, retry_count: %r, %r, %r",
                self.reuse_port,
                self.retry_interval,
                self.retry_count,
            )
        self._endpoint_error = None

        # grab the loop to create tasks and endpoints
        loop: asyncio.events.AbstractEventLoop = asyncio.get_running_loop()

        # save the local address to check for reflections
        self.local_address = address.addrTuple
        if _debug:
            IPv6DatagramServer._debug("    - local_address: %r", self.local_address)

        # initialized in set_local_transport_protocol callback
        self.transport = None
        self.protocol = None

        # the address tuple contains the interface index as the last element,
        # like ('::', 47808, 0, 0) for any interface, or if attempting to bind
        # to a specific interface, the result of socket.if_nametoindex()
        self.interface_index = address.addrTuple[-1]
        if _debug:
            IPv6DatagramServer._debug("    - interface_index: %r", self.interface_index)

        # easy call to create a local endpoint
        local_endpoint_task = loop.create_task(
            self.retrying_create_datagram_endpoint(
                loop, address.addrTuple, bind_socket=bind_socket
            )
        )
        if _debug:
            IPv6DatagramServer._debug(
                "    - local_endpoint_task: %r", local_endpoint_task
            )
        local_endpoint_task.add_done_callback(
            functools.partial(self.set_local_transport_protocol, address)
        )

        # keep a list of things that need to complete before sending stuff
        self._transport_tasks = [local_endpoint_task]

    def create_socket(self, addrTuple: Tuple[str, int, int, int]) -> socket.socket:
        """
        Create a socket bound to the address and joined to the multicast
        group(s), closing it if any of that fails.
        """
        local_socket = socket.socket(family=socket.AF_INET6, type=socket.SOCK_DGRAM)
        if _debug:
            IPv6DatagramServer._debug("create_socket %r", local_socket)

        try:
            # share the port with other sockets, every socket gets a copy
            # of a multicast but unicast traffic is split between them
            if self.reuse_port:
                local_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)

            # join the IANA assigned link-local multicast group
            # TODO allow multiple/configurable multicast groups
            for group in ["ff02::bac0"]:
                local_socket.setsockopt(
                    socket.IPPROTO_IPV6,
                    socket.IPV6_JOIN_GROUP,
                    struct.pack(
                        "16sI",
                        socket.inet_pton(socket.AF_INET6, group),
                        self.interface_index,
                    ),
                )
            local_socket.bind(addrTuple)
        except BaseException:
            local_socket.close()
            raise

        return local_socket

    async def retrying_create_datagram_endpoint(
        self,
        loop: asyncio.events.AbstractEventLoop,
        addrTuple: Tuple[str, int, int, int],
        bind_socket: Optional[socket.socket] = None,
    ):
        """
        Repeat attempts to create the socket and datagram endpoint, sometimes
        during boot the interface isn't ready or the port is still in use by
        another process.  The first failure is reported on stderr; after
        `retry_count` failed attempts (if it is not zero) the OSError is
        raised.  A socket that was provided by the application is not
        retried.
        """

        # Factory that wires .server on the protocol BEFORE the socket can
        # deliver anything — see the matching comment in ipv4/__init__.py.
        def protocol_factory() -> "IPv6DatagramProtocol":
            protocol = IPv6DatagramProtocol()
            protocol.server = self
            return protocol

        if bind_socket:
            return await loop.create_datagram_endpoint(
                protocol_factory, sock=bind_socket
            )

        attempt = 0
        while True:
            try:
                local_socket = self.create_socket(addrTuple)
                try:
                    return await loop.create_datagram_endpoint(
                        protocol_factory,
                        sock=local_socket,
                    )
                except BaseException:
                    local_socket.close()
                    raise
            except OSError as err:
                attempt += 1
                if _debug:
                    IPv6DatagramServer._debug(
                        "    - could not create datagram endpoint %r (%d): %r",
                        addrTuple,
                        attempt,
                        err,
                    )
                giving_up = self.retry_count and (attempt >= self.retry_count)
                if giving_up:
                    sys.stderr.write(
                        f"bacpypes3: cannot bind UDP [{addrTuple[0]}]:{addrTuple[1]}:"
                        f" {err}, giving up after {attempt} attempt(s)\n"
                    )
                    raise
                if attempt == 1:
                    sys.stderr.write(
                        f"bacpypes3: cannot bind UDP [{addrTuple[0]}]:{addrTuple[1]}:"
                        f" {err}, retrying every {self.retry_interval}s\n"
                    )
                await asyncio.sleep(self.retry_interval)

    async def ready(self) -> None:
        """
        Wait for the socket to be bound.  If binding failed (the retry count
        was exhausted) the OSError is raised, every time.  With a retry count
        of zero the bind is retried forever and this keeps waiting.
        """
        if self._transport_tasks:
            if _debug:
                IPv6DatagramServer._debug(
                    "ready, waiting for tasks: %r", self._transport_tasks
                )
            await asyncio.gather(*self._transport_tasks)
            self._transport_tasks = []

    def set_local_transport_protocol(self, address, task):
        if _debug:
            IPv6DatagramServer._debug(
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
            IPv6DatagramServer._debug(
                "    - transport, protocol: %r, %r", transport, protocol
            )

        # make these the correct type
        self.transport = cast(asyncio.DatagramTransport, transport)
        self.protocol = cast(IPv6DatagramProtocol, protocol)

        # tell the protocol instance created that it should talk back to us
        self.protocol.server = self

    async def indication(self, pdu: PDU) -> None:
        if _debug:
            IPv6DatagramServer._debug("indication %r", pdu)

        # wait for set_local_transport_protocol to have been called
        await self.ready()

        # downstream packets can have a specific or local broadcast address
        if isinstance(pdu.pduDestination, LocalBroadcast):
            pdu_destination = IPv6LinkLocalMulticastAddress(
                port=self.local_address[1], interface=self.interface_index
            ).addrTuple
        elif isinstance(pdu.pduDestination, IPv6Address):
            pdu_destination = pdu.pduDestination.addrTuple
        else:
            raise ValueError("invalid destination: {pdu.pduDestination}")
        if _debug:
            IPv6DatagramServer._debug("    - pdu_destination: %r", pdu_destination)

        # send it along
        self.transport.sendto(pdu.pduData, pdu_destination)

    async def confirmation(self, pdu: PDU) -> None:
        if _debug:
            IPv6DatagramServer._debug("confirmation %r", pdu)

        assert isinstance(pdu.pduSource, IPv6Address)
        if pdu.pduSource.addrTuple[:2] == self.local_address[:2]:
            if _debug:
                IPv6DatagramServer._debug("    - broadcast/reflected?")

        # up the stack it goes
        await self.response(pdu)

    def close(self) -> None:
        if _debug:
            IPv6DatagramServer._debug("close")

        # stop trying to create the endpoint
        for task in self._transport_tasks:
            if not task.done():
                task.cancel()

        # close the transport
        if self.transport:
            self.transport.close()
