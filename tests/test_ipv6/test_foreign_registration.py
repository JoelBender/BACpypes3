#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Foreign Device Registration (IPv6)
----------------------------------

The first two tests cover broadcasts sent while the BBMD registration is
still in process. Such a broadcast waits for the registration response, and
is dropped if the response doesn't arrive in time.

The rest of the file checks the registration timers in
`bacpypes3.ipv6.service.BIPForeign` (ASHRAE 135 Annex U.4.5). It mirrors
`tests/test_ipv4/test_foreign_registration.py`, which describes the
registration life cycle and the original failures in more detail. The
differences for BACnet/IPv6:

- Requests and BVLC-Results carry the sender's virtual address (VMAC).
- The BVLC-Result codes are different (Annex U.2.1.1). The
  Register-Foreign-Device NAK is 0x0090, the Distribute-Broadcast-To-Network
  NAK is 0x00C0, and 0x0030 is the Address-Resolution NAK, which has nothing
  to do with registration.

As in the IPv4 file, the timing tests run on the `clocked_test` virtual
clock, with a `FakeBBMD` below `BIPForeign` that records requests and
answers them according to a per-test policy.
"""

import asyncio
from typing import Callable, List, Optional, Tuple

import pytest

from bacpypes3.comm import Server, bind
from bacpypes3.ipv6 import service
from bacpypes3.ipv6.bvll import (
    LPDU,
    DistributeBroadcastToNetwork,
    RegisterForeignDevice,
    Result,
)
from bacpypes3.pdu import IPv6Address, LocalBroadcast, PDU, VirtualAddress


class Sink(Server[LPDU]):
    def __init__(self) -> None:
        super().__init__()
        self.pdus = []

    async def indication(self, pdu: LPDU) -> None:
        self.pdus.append(pdu)


@pytest.fixture
async def foreign_device():
    foreign = service.BIPForeign(
        virtual_address=VirtualAddress(bytes.fromhex("010203"))
    )
    foreign.bbmdAddress = IPv6Address("[fd77:3:b::10]")
    foreign.bbmdRegistrationStatus = -1
    sink = Sink()
    bind(foreign, sink)
    return foreign, sink


async def test_broadcast_waits_for_registration(foreign_device):
    foreign, sink = foreign_device

    task = asyncio.ensure_future(
        foreign.indication(PDU(b"xyz", destination=LocalBroadcast()))
    )
    await asyncio.sleep(0.01)
    assert not task.done()

    foreign.bbmdRegistrationStatus = 0
    foreign._registration_event.set()
    await task

    assert len(sink.pdus) == 1
    assert isinstance(sink.pdus[0], DistributeBroadcastToNetwork)
    assert sink.pdus[0].pduDestination == foreign.bbmdAddress


async def test_broadcast_dropped_without_registration(foreign_device, monkeypatch):
    foreign, sink = foreign_device
    monkeypatch.setattr(service, "REGISTRATION_TIMEOUT", 0.01)

    await foreign.indication(PDU(b"xyz", destination=LocalBroadcast()))

    assert sink.pdus == []


#
#   Registration timing
#

# the BBMD the foreign device registers with, and some other station
BBMD_ADDRESS = IPv6Address("[fd77:3:b::10]")
OTHER_ADDRESS = IPv6Address("[fd77:3:b::99]")

# virtual addresses of the foreign device and of the BBMD
FD_VMAC = VirtualAddress(bytes.fromhex("010203"))
BBMD_VMAC = VirtualAddress(bytes.fromhex("0a0b0c"))

# time-to-live and the matching retry interval, min(5, ttl)
TTL = 10
RETRY = 5

# BVLC-Result codes from Annex U.2.1.1
SUCCESSFUL_COMPLETION = 0x0000
ADDRESS_RESOLUTION_NAK = 0x0030
REGISTER_FOREIGN_DEVICE_NAK = 0x0090
DISTRIBUTE_BROADCAST_TO_NETWORK_NAK = 0x00C0

# a reply policy is given the request number (1, 2, ...) and returns the
# result code to answer with, or None to stay silent
ReplyPolicy = Callable[[int], Optional[int]]


def always_ack(n: int) -> Optional[int]:
    return SUCCESSFUL_COMPLETION


class FakeBBMD(Server[LPDU]):
    """
    Sits below the BIPForeign object in place of the UDP stack. It records
    every Register-Foreign-Device request as (virtual time, time-to-live) and
    answers it according to `self.policy`. Other PDUs are kept in
    `self.other`.
    """

    def __init__(self, clock) -> None:
        super().__init__()
        self.clock = clock
        self.policy: ReplyPolicy = always_ack
        self.requests: List[Tuple[float, int]] = []
        self.other: List[LPDU] = []

    async def indication(self, pdu: LPDU) -> None:
        if not isinstance(pdu, RegisterForeignDevice):
            self.other.append(pdu)
            return

        # the request has to identify the foreign device by its VMAC
        assert pdu.bvlciSourceVirtualAddress == FD_VMAC
        self.requests.append((self.clock.loop.time(), pdu.bvlciTimeToLive))

        # a time-to-live of zero is the unregister request, it is not answered
        if pdu.bvlciTimeToLive == 0:
            return

        code = self.policy(len(self.requests))
        if code is not None:
            await self.reply(code)

    async def reply(self, code: int, source: IPv6Address = BBMD_ADDRESS) -> None:
        """Send a BVLC-Result up to the foreign device."""
        result = Result(BBMD_VMAC, code)
        result.pduSource = source
        await self.response(result)

    def request_times(self) -> List[float]:
        """Virtual times of the registration requests (not the unregister)."""
        return [round(when, 3) for when, ttl in self.requests if ttl != 0]


@pytest.fixture
async def registering_device(clocked_test):
    """
    A BIPForeign bound to a FakeBBMD, running on the virtual clock. The
    teardown stops every timer the object may still have so that a failing
    test doesn't leave callbacks for the next one.
    """
    foreign = service.BIPForeign(virtual_address=FD_VMAC)
    bbmd = FakeBBMD(clocked_test)
    bind(foreign, bbmd)

    yield foreign, bbmd, clocked_test

    foreign.unregister()
    foreign._stop_tracking_registration()


async def test_renews_once_per_ttl(registering_device):
    """
    The BBMD acknowledges every request. The only requests are the first
    one and the renewals, one per TTL: 0, 10, 20, 30, 40. A retry timer left
    running after an acknowledgement would add requests at 5, 15, and so on.
    """
    foreign, bbmd, clock = registering_device

    foreign.register(BBMD_ADDRESS, TTL)
    await clock.advance(45)

    assert bbmd.request_times() == [0, 10, 20, 30, 40]
    assert all(ttl == TTL for _, ttl in bbmd.requests)
    assert foreign.bbmdRegistrationStatus == 0
    assert foreign._registration_event.is_set()


async def test_register_twice_sends_one_request(registering_device):
    """
    Calling `register()` again while a registration is starting, or is
    already active, must not start a second set of timers.
    """
    foreign, bbmd, clock = registering_device

    foreign.register(BBMD_ADDRESS, TTL)
    foreign.register(BBMD_ADDRESS, TTL)
    await clock.advance(1)
    foreign.register(BBMD_ADDRESS, TTL)
    await clock.advance(20)

    assert bbmd.request_times() == [0, 10, 20]


async def test_retries_until_acked(registering_device):
    """
    The BBMD ignores the first three requests and then acknowledges. The
    request is retried every min(5, TTL) = 5 seconds (0, 5, 10, 15) until it
    is acknowledged at 15. After that the device renews once per TTL (25,
    35). Status is "in process" (-1) until the acknowledgement and 0 after.
    """
    foreign, bbmd, clock = registering_device
    bbmd.policy = lambda n: None if n <= 3 else SUCCESSFUL_COMPLETION

    foreign.register(BBMD_ADDRESS, TTL)
    await clock.advance(12)
    assert bbmd.request_times() == [0, 5, 10]
    assert foreign.bbmdRegistrationStatus == -1
    assert not foreign._registration_event.is_set()

    await clock.advance(24)
    assert bbmd.request_times() == [0, 5, 10, 15, 25, 35]
    assert foreign.bbmdRegistrationStatus == 0
    assert foreign._registration_event.is_set()


async def test_duplicate_ack_does_not_multiply_timers(registering_device):
    """
    Two extra copies of the acknowledgement arrive after the first one.
    Only the first matches the outstanding request, and the copies must be
    ignored. Before the fix, each copy left the existing renewal timer
    running and started another one. Every extra timer then had its own
    5 second retry chain, so the request rate grew with each renewal. After
    the fix the timing is the same as in the normal case.
    """
    foreign, bbmd, clock = registering_device

    foreign.register(BBMD_ADDRESS, TTL)
    await clock.advance(1)
    await bbmd.reply(SUCCESSFUL_COMPLETION)
    await bbmd.reply(SUCCESSFUL_COMPLETION)
    await clock.advance(40)

    assert bbmd.request_times() == [0, 10, 20, 30, 40]
    assert foreign.bbmdRegistrationStatus == 0


async def test_ack_after_nak_is_accepted(registering_device):
    """
    The BBMD refuses the first request with a Register-Foreign-Device NAK
    (0x0090) and accepts the retry at t=5. Before the fix, the NAK cleared
    the "request outstanding" state for good, so every later acknowledgement
    was ignored. The device retried every 5 seconds forever and stayed at
    status 0x0090. After the fix the retry's acknowledgement registers the
    device, and it renews at 15 and 25.
    """
    foreign, bbmd, clock = registering_device
    bbmd.policy = lambda n: REGISTER_FOREIGN_DEVICE_NAK if n == 1 else 0

    foreign.register(BBMD_ADDRESS, TTL)
    await clock.advance(1)
    assert foreign.bbmdRegistrationStatus == REGISTER_FOREIGN_DEVICE_NAK
    assert not foreign._registration_event.is_set()

    await clock.advance(25)
    assert bbmd.request_times() == [0, 5, 15, 25]
    assert foreign.bbmdRegistrationStatus == 0
    assert foreign._registration_event.is_set()


async def test_unrelated_result_ignored(registering_device):
    """
    While the device is registered, two BVLC-Results arrive that don't
    answer a registration request: a Register-Foreign-Device NAK from a
    station that isn't the BBMD, and an Address-Resolution NAK (0x0030) from
    the BBMD. In IPv4, 0x0030 is the Register-Foreign-Device NAK, so this
    also checks that the IPv6 code values are used. Neither Result may
    change the registration status or the renewal timing.
    """
    foreign, bbmd, clock = registering_device

    foreign.register(BBMD_ADDRESS, TTL)
    await clock.advance(1)
    await bbmd.reply(REGISTER_FOREIGN_DEVICE_NAK, source=OTHER_ADDRESS)
    await bbmd.reply(ADDRESS_RESOLUTION_NAK)
    assert foreign.bbmdRegistrationStatus == 0
    assert foreign._registration_event.is_set()

    await clock.advance(30)
    assert bbmd.request_times() == [0, 10, 20, 30]
    assert foreign.bbmdRegistrationStatus == 0


async def test_dbtn_nak_triggers_reregistration(registering_device):
    """
    A Distribute-Broadcast-To-Network NAK (0x00C0) from the BBMD means it has
    no foreign device table entry for this device, for example because it
    restarted. The device registers again right away (t=1) instead of
    waiting up to a full TTL for the next renewal. The renewal schedule then
    restarts from the new acknowledgement (11, 21).
    """
    foreign, bbmd, clock = registering_device

    foreign.register(BBMD_ADDRESS, TTL)
    await clock.advance(1)
    await bbmd.reply(DISTRIBUTE_BROADCAST_TO_NETWORK_NAK)
    await clock.advance(21)

    assert bbmd.request_times() == [0, 1, 11, 21]
    assert foreign.bbmdRegistrationStatus == 0


async def test_dbtn_nak_while_pending_does_not_add_request(registering_device):
    """
    The same NAK as above, but a renewal request (t=10) is still waiting
    for an answer and a retry is already scheduled for t=15. The NAK must
    not send another request, so the only requests are 10 and 15.
    """
    foreign, bbmd, clock = registering_device
    bbmd.policy = lambda n: SUCCESSFUL_COMPLETION if n in (1, 3) else None

    foreign.register(BBMD_ADDRESS, TTL)
    await clock.advance(11)
    await bbmd.reply(DISTRIBUTE_BROADCAST_TO_NETWORK_NAK)
    await clock.advance(5)

    assert bbmd.request_times() == [0, 10, 15]
    assert foreign.bbmdRegistrationStatus == 0


async def test_expiry_keeps_retrying(registering_device):
    """
    The device registers at t=0, and then the BBMD goes silent. Retries
    follow the unanswered renewal at 10 (15 ... 40). At TTL + 30 = 40 the
    registration has definitely expired (U.4.5.3). The status goes back to
    "in process" (-1) and the event is cleared. Before the fix, expiry
    stopped registration for good. Now the retries continue (45), and when
    the BBMD answers again the device is registered and renews at 55.
    """
    foreign, bbmd, clock = registering_device
    bbmd.policy = lambda n: SUCCESSFUL_COMPLETION if n == 1 else None

    foreign.register(BBMD_ADDRESS, TTL)
    await clock.advance(41)
    assert bbmd.request_times() == [0, 10, 15, 20, 25, 30, 35, 40]
    assert foreign.bbmdRegistrationStatus == -1
    assert not foreign._registration_event.is_set()

    # the BBMD is back
    bbmd.policy = always_ack
    await clock.advance(15)
    assert bbmd.request_times() == [0, 10, 15, 20, 25, 30, 35, 40, 45, 55]
    assert foreign.bbmdRegistrationStatus == 0
    assert foreign._registration_event.is_set()


async def test_unregister_stops_everything(registering_device):
    """
    `unregister()` sends one Register-Foreign-Device with a time-to-live of
    zero, and after that no timer may send anything else.
    """
    foreign, bbmd, clock = registering_device

    foreign.register(BBMD_ADDRESS, TTL)
    await clock.advance(1)
    foreign.unregister()
    await clock.advance(120)

    assert bbmd.requests == [(0, TTL), (1, 0)]
    assert foreign.bbmdRegistrationStatus == -2
    assert not foreign._registration_event.is_set()
    assert not any(isinstance(pdu, DistributeBroadcastToNetwork) for pdu in bbmd.other)
