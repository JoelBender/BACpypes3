#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Test Who-Is / I-Am race conditions
-----------------------------------

Regression tests for two related bugs triggered when more than one I-Am
is processed for the same pending Who-Is before the event loop has a
chance to run the WhoIsFuture's "done" callback:

1. WhoIsFuture.match() / who_is_timeout() call ``future.set_result()``
   without checking whether the future is already done, so a duplicate,
   retransmitted, or simply a second I-Am arriving for an
   already-resolved Who-Is raises ``asyncio.InvalidStateError``. This is
   easy to trigger on any network where more than one device answers a
   Who-Is close together (all devices behind one router/gateway address,
   or a busy segment with many devices), and gets *more* likely to fire
   the more devices are on the network, not less.

2. Application.indication()'s generic exception handler unconditionally
   builds an ``Error`` APDU using the offending request as context,
   before checking whether that request was even a confirmed service
   that could receive a response. Building an ``Error`` requires
   ``apduInvokeID``, which unconfirmed requests (such as ``IAmRequest``)
   do not have, so handling *any* exception raised while processing an
   unconfirmed request itself raises ``AttributeError`` and masks the
   original exception.
"""

import asyncio
import ipaddress
from typing import Callable, Any

import pytest

from bacpypes3.service import device as device_service
from bacpypes3.debugging import bacpypes_debugging, ModuleLogger
from bacpypes3.pdu import Address
from bacpypes3.primitivedata import ObjectIdentifier
from bacpypes3.apdu import IAmRequest
from bacpypes3.app import Application

# some debugging
_debug = 0
_log = ModuleLogger(globals())


def _i_am(address: Address, instance: int = 100) -> IAmRequest:
    """Build an I-Am as if it had just arrived from `address`."""
    return IAmRequest(
        iAmDeviceIdentifier=ObjectIdentifier(("device", instance)),
        maxAPDULengthAccepted=1024,
        segmentationSupported="noSegmentation",
        vendorID=999,
        source=address,
    )


@bacpypes_debugging
class TestWhoIsIAmRace:
    _debug: Callable[..., None]

    @pytest.mark.asyncio
    async def test_duplicate_i_am_does_not_crash_matching_who_is(self) -> None:
        """
        Two I-Am responses for the same address, processed back-to-back
        (i.e. before the loop runs the future's done-callback and removes
        it from app._who_is_futures), must not raise InvalidStateError.
        This is the shape of a device that answers twice, or of a Who-Is
        broadcast that many devices reply to close together.
        """
        if _debug:
            TestWhoIsIAmRace._debug("test_duplicate_i_am_does_not_crash_matching_who_is")

        app = Application()
        address = Address("10.0.0.1")

        who_is_future = app.who_is(address=address, timeout=3.0)

        # first I-Am resolves the (only_one=True) future inside match()
        await app.do_IAmRequest(_i_am(address))

        # second I-Am for the same address arrives before the loop has run
        # the future's done-callback (do_IAmRequest never awaits anything
        # that suspends, so this happens synchronously within the test) -
        # this must be handled, not raise
        await app.do_IAmRequest(_i_am(address))

        result = await who_is_future
        assert len(result) == 1

        app.close()

    @pytest.mark.asyncio
    async def test_late_timeout_after_match_does_not_crash(self) -> None:
        """
        If an I-Am resolves the future via match() and the scheduled
        who_is_timeout() callback fires anyway before who_is_done() has
        run (the done-callback is scheduled with call_soon, not run
        synchronously), who_is_timeout() must not raise
        InvalidStateError either.
        """
        if _debug:
            TestWhoIsIAmRace._debug("test_late_timeout_after_match_does_not_crash")

        app = Application()
        address = Address("10.0.0.2")

        who_is_future = app.who_is(address=address, timeout=3.0)
        assert len(app._who_is_futures) == 1
        pending = app._who_is_futures[0]

        await app.do_IAmRequest(_i_am(address))
        assert pending.future.done()

        # simulate the scheduled timeout firing before the done-callback
        # has had a chance to run and cancel it
        pending.who_is_timeout()

        result = await who_is_future
        assert len(result) == 1

        app.close()

    @pytest.mark.asyncio
    async def test_broadcast_who_is_survives_many_replies(self) -> None:
        """
        A global (not only_one) Who-Is that collects many I-Ams must
        still work, and a duplicate reply for a device already recorded
        must not crash the collection.
        """
        if _debug:
            TestWhoIsIAmRace._debug("test_broadcast_who_is_survives_many_replies")

        app = Application()
        who_is_future = app.who_is(timeout=3.0)

        addresses = [Address(f"10.0.0.{i}") for i in range(1, 9)]
        for i, addr in enumerate(addresses):
            await app.do_IAmRequest(_i_am(addr, instance=100 + i))
        # a duplicate/retransmitted reply for one already-seen device
        await app.do_IAmRequest(_i_am(addresses[0], instance=100))

        pending = app._who_is_futures[0]
        pending.who_is_timeout()

        result = await who_is_future
        assert len(result) == len(addresses)

        app.close()

    @pytest.mark.asyncio
    async def test_exception_handling_unconfirmed_request_does_not_crash(self) -> None:
        """
        An exception raised while processing an *unconfirmed* request
        (I-Am has no do_IAmRequest failure path in normal use, but any
        unconfirmed request handler can raise - e.g. exactly the
        InvalidStateError from the two tests above, before they were
        fixed) must be logged, not turned into a second crash while
        Application.indication() tries to build an Error APDU that
        requires a confirmed request's apduInvokeID.
        """
        if _debug:
            TestWhoIsIAmRace._debug(
                "test_exception_handling_unconfirmed_request_does_not_crash"
            )

        app = Application()
        address = Address("10.0.0.3")

        async def do_IAmRequest_raises(apdu: Any) -> None:
            raise RuntimeError("simulated failure handling an unconfirmed request")

        app.do_IAmRequest = do_IAmRequest_raises  # type: ignore[method-assign]

        # must not raise AttributeError building an Error() for a request
        # with no apduInvokeID - the exception is logged and swallowed,
        # exactly as it already is for any other unconfirmed request
        await app.indication(_i_am(address))

        app.close()


class _FakeServer:
    """Stands in for an IPv4DatagramServer, only the broadcast address."""

    def __init__(self, broadcast_address):
        self.broadcast_address = broadcast_address


class _FakeLinkLayer:
    def __init__(self, broadcast_address):
        self.server = _FakeServer(broadcast_address)

    def close(self):
        pass


@bacpypes_debugging
class TestWhoIsDirectedBroadcast:
    """
    A Who-Is sent to an IPv4 directed broadcast address (#48) is answered by
    every device on the subnet from its own address, so it must collect the
    I-Am's like a broadcast rather than wait for one from the broadcast
    address itself.
    """

    _debug: Callable[..., None]

    @pytest.fixture(autouse=True)
    def no_host_interfaces(self, monkeypatch):
        """Make the tests independent of the subnets of the test machine."""
        monkeypatch.setattr(device_service, "_host_ipv4_broadcast_addresses", set)

    async def _collect(self, app: Application, address: Address) -> list:
        """Send a Who-Is to `address`, answer it from two devices on the
        10.0.1.0/24 subnet and return what it collected."""
        who_is_future = app.who_is(address=address, timeout=3.0)
        await app.do_IAmRequest(_i_am(Address("10.0.1.5"), instance=105))
        await app.do_IAmRequest(_i_am(Address("10.0.1.6"), instance=106))

        if not who_is_future.done():
            app._who_is_futures[0].who_is_timeout()
        return await who_is_future

    async def test_broadcast_with_prefix(self) -> None:
        app = Application()
        result = await self._collect(app, Address("10.0.1.255/24"))
        assert sorted(i_am.iAmDeviceIdentifier[1] for i_am in result) == [105, 106]
        app.close()

    async def test_limited_broadcast(self) -> None:
        app = Application()
        result = await self._collect(app, Address("255.255.255.255"))
        assert len(result) == 2
        app.close()

    async def test_broadcast_of_link_layer_subnet(self) -> None:
        app = Application()
        app.link_layers["network-port"] = _FakeLinkLayer(("10.0.1.255", 47808))
        result = await self._collect(app, Address("10.0.1.255"))
        assert len(result) == 2
        app.close()

    async def test_broadcast_of_ipv4_app_server(self) -> None:
        app = Application()
        app.server = _FakeServer(("10.0.1.255", 47808))
        result = await self._collect(app, Address("10.0.1.255"))
        assert len(result) == 2
        app.close()

    async def test_broadcast_of_host_subnet(self, monkeypatch) -> None:
        """A wildcard address (--address 0.0.0.0) has no subnet, so the
        subnets of the host are checked."""
        monkeypatch.setattr(
            device_service,
            "_host_ipv4_broadcast_addresses",
            lambda: {ipaddress.IPv4Address("10.0.1.255")},
        )
        app = Application()
        result = await self._collect(app, Address("10.0.1.255"))
        assert len(result) == 2
        app.close()

    async def test_station_still_filters(self) -> None:
        """A Who-Is to one device still only accepts its I-Am."""
        app = Application()
        app.link_layers["network-port"] = _FakeLinkLayer(("10.0.1.255", 47808))
        result = await self._collect(app, Address("10.0.1.6"))
        assert [i_am.pduSource for i_am in result] == [Address("10.0.1.6")]
        app.close()

    async def test_unknown_subnet_is_a_station(self) -> None:
        """Without a prefix, a link layer or host subnet to go by, an
        address ending in .255 can be a station on a larger subnet."""
        app = Application()
        result = await self._collect(app, Address("10.0.1.255"))
        assert result == []
        app.close()

    def test_host_broadcast_addresses(self, monkeypatch) -> None:
        class IP:
            def __init__(self, ip, network_prefix):
                self.ip = ip
                self.network_prefix = network_prefix

        class Adapter:
            ips = [
                IP("10.0.1.33", 24),
                IP("192.168.7.2", 31),  # point-to-point, no broadcast
                IP(("fe80::1", 0, 0), 64),  # IPv6 is a tuple
            ]

        class FakeIfaddr:
            @staticmethod
            def get_adapters():
                return [Adapter()]

        monkeypatch.undo()
        monkeypatch.setattr(device_service, "ifaddr", FakeIfaddr)
        assert device_service._host_ipv4_broadcast_addresses() == {
            ipaddress.IPv4Address("10.0.1.255")
        }

        monkeypatch.setattr(device_service, "ifaddr", None)
        assert device_service._host_ipv4_broadcast_addresses() == set()
