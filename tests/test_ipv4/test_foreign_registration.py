#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Foreign Device Registration Timing (IPv4)
-----------------------------------------

These tests exercise the timers inside `bacpypes3.ipv4.service.BIPForeign`, the
link layer service access point used by an application that registers with a
BBMD as a foreign device (ASHRAE 135 Annex J.5.2).

The registration life cycle that the tests check:

1. `register(bbmd, ttl)` sends a Register-Foreign-Device request.
2. Until the BBMD answers, the request is retried every `min(5, ttl)` seconds.
3. A BVLC-Result with code 0x0000 (successful completion) means the device is
   registered. The device renews the registration once per `ttl` seconds.
4. The BBMD keeps an entry for `ttl` plus a 30 second grace period (J.5.2.3).
   If no renewal is acknowledged within `ttl + 30` seconds, the registration
   has definitely expired. The device keeps trying to register again until
   `unregister()` is called.

Each test drives `BIPForeign` on a virtual clock (the `clocked_test` fixture
from `tests/clocked_test.py`), so retry and renewal timing is deterministic
and a test that covers minutes of BACnet time runs in milliseconds. Below
`BIPForeign` is a `FakeBBMD` that records each Register-Foreign-Device request
with its virtual time and answers according to a per-test policy. A test can
also inject a BVLC-Result by hand to simulate a late, duplicate, or unrelated
reply.

Before these tests were written, `BIPForeign` used `_registration_handle`
both as the renewal timer and as the "request outstanding" flag. Duplicate
replies, NAKs, and unrelated BVLC-Results corrupted that state, which led to
a growing storm of registration requests, replies being ignored, and
registrations that stopped for good. Each test's docstring describes the
failure it guards against.
"""

from typing import Callable, List, Optional, Tuple

import pytest

from bacpypes3.comm import Server, bind
from bacpypes3.ipv4.bvll import (
    LPDU,
    DistributeBroadcastToNetwork,
    RegisterForeignDevice,
    Result,
)
from bacpypes3.ipv4.service import BIPForeign
from bacpypes3.pdu import IPv4Address

# the BBMD the foreign device registers with, and some other station
BBMD_ADDRESS = IPv4Address("10.0.0.1")
OTHER_ADDRESS = IPv4Address("10.0.0.99")

# a time-to-live long enough that the retry interval, min(5, ttl), is
# different from the renewal interval, so the two can be told apart
TTL = 10
RETRY = 5

# BVLC-Result codes from Annex J.2.1.1
SUCCESSFUL_COMPLETION = 0x0000
WRITE_BDT_NAK = 0x0010
REGISTER_FOREIGN_DEVICE_NAK = 0x0030
DISTRIBUTE_BROADCAST_TO_NETWORK_NAK = 0x0060

# a reply policy is given the request number (1, 2, ...) and returns the
# result code to answer with, or None to stay silent
ReplyPolicy = Callable[[int], Optional[int]]


def always_ack(n: int) -> Optional[int]:
    return SUCCESSFUL_COMPLETION


def silent(n: int) -> Optional[int]:
    return None


class FakeBBMD(Server[LPDU]):
    """
    Sits below the BIPForeign object in place of the UDP stack. It records
    every Register-Foreign-Device request as (virtual time, time-to-live) and
    answers it according to `self.policy`. Other PDUs are kept in
    `self.other` so a test can check that nothing unexpected was sent.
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

        self.requests.append((self.clock.loop.time(), pdu.bvlciTimeToLive))

        # a time-to-live of zero is the unregister request, it is not answered
        if pdu.bvlciTimeToLive == 0:
            return

        code = self.policy(len(self.requests))
        if code is not None:
            await self.reply(code)

    async def reply(self, code: int, source: IPv4Address = BBMD_ADDRESS) -> None:
        """Send a BVLC-Result up to the foreign device."""
        result = Result(code=code)
        result.pduSource = source
        await self.response(result)

    def request_times(self) -> List[float]:
        """Virtual times of the registration requests (not the unregister)."""
        return [round(when, 3) for when, ttl in self.requests if ttl != 0]


@pytest.fixture
async def foreign_device(clocked_test):
    """
    A BIPForeign bound to a FakeBBMD, running on the virtual clock. The
    teardown stops every timer the object may still have so that a failing
    test doesn't leave callbacks for the next one.
    """
    foreign = BIPForeign()
    bbmd = FakeBBMD(clocked_test)
    bind(foreign, bbmd)

    yield foreign, bbmd, clocked_test

    foreign.unregister()
    foreign._stop_tracking_registration()


async def test_renews_once_per_ttl(foreign_device):
    """
    The normal case: the BBMD acknowledges every request.

    The first request goes out as soon as the event loop runs, at t=0. After
    the acknowledgement, the only timer that should send anything is the
    renewal, once every TTL seconds. Over 45 seconds that is exactly five
    requests at 0, 10, 20, 30, and 40. A retry timer left over from a request
    that was already acknowledged would show up as extra requests at 5, 15,
    and so on.
    """
    foreign, bbmd, clock = foreign_device

    foreign.register(BBMD_ADDRESS, TTL)
    await clock.advance(45)

    assert bbmd.request_times() == [0, 10, 20, 30, 40]
    assert all(ttl == TTL for _, ttl in bbmd.requests)
    assert foreign.bbmdRegistrationStatus == 0
    assert foreign._registration_event.is_set()


async def test_register_twice_sends_one_request(foreign_device):
    """
    Calling `register()` again while a registration is starting, or is
    already active, must not start a second, independent set of timers.
    Otherwise every extra call would add another request per TTL.
    """
    foreign, bbmd, clock = foreign_device

    foreign.register(BBMD_ADDRESS, TTL)
    foreign.register(BBMD_ADDRESS, TTL)
    await clock.advance(1)
    foreign.register(BBMD_ADDRESS, TTL)
    await clock.advance(20)

    assert bbmd.request_times() == [0, 10, 20]


async def test_retries_until_acked(foreign_device):
    """
    The BBMD doesn't answer the first three requests (it might be down, or
    the packets lost), and then starts acknowledging.

    While no answer has arrived, the request is retried every
    min(5, TTL) = 5 seconds: at 0, 5, 10, and then 15, which is the one that
    gets acknowledged. From then on the device is registered and goes back to
    renewing once per TTL, at 25 and 35. Status is "in process" (-1) during
    the retries and 0 after the acknowledgement.
    """
    foreign, bbmd, clock = foreign_device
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


async def test_duplicate_ack_does_not_multiply_timers(foreign_device):
    """
    The BBMD acknowledges the request, and then two more copies of the
    acknowledgement arrive. This happens on real networks when a slow reply
    crosses a retry, so the BBMD answers both, or when a router duplicates
    a packet.

    Only the first acknowledgement matches the outstanding request. The
    copies have to be ignored. Before the fix, each copy was taken as a
    fresh registration. The existing renewal timer was dropped without being
    cancelled and a new one was started, so every copy added another renewal
    timer. Each of those then started its own 5 second retry chain, and the
    request rate grew with every renewal (25 requests in 5 seconds at
    TTL=1 in the original reproduction).

    After the fix the request times are the same as in the normal case: one
    per TTL.
    """
    foreign, bbmd, clock = foreign_device

    foreign.register(BBMD_ADDRESS, TTL)
    await clock.advance(1)
    await bbmd.reply(SUCCESSFUL_COMPLETION)
    await bbmd.reply(SUCCESSFUL_COMPLETION)
    await clock.advance(40)

    assert bbmd.request_times() == [0, 10, 20, 30, 40]
    assert foreign.bbmdRegistrationStatus == 0


async def test_ack_after_nak_is_accepted(foreign_device):
    """
    The BBMD refuses the first request with a Register-Foreign-Device NAK
    (0x0030), for example because its foreign device table is full, and then
    accepts the next one.

    After the NAK the status is the NAK code and broadcasts aren't
    distributed. The device keeps retrying every 5 seconds, and the next
    acknowledgement has to be accepted. Before the fix, the NAK cleared the
    "request outstanding" state for good. Every later acknowledgement was
    treated as unsolicited and ignored, so the device retried every 5
    seconds forever and never registered. The status stayed at 0x0030 even
    though the BBMD had accepted the registration.

    After the fix the retry at t=5 is acknowledged, the device is
    registered, and it renews at 15 and 25.
    """
    foreign, bbmd, clock = foreign_device
    bbmd.policy = lambda n: REGISTER_FOREIGN_DEVICE_NAK if n == 1 else 0

    foreign.register(BBMD_ADDRESS, TTL)
    await clock.advance(1)
    assert foreign.bbmdRegistrationStatus == REGISTER_FOREIGN_DEVICE_NAK
    assert not foreign._registration_event.is_set()

    await clock.advance(25)
    assert bbmd.request_times() == [0, 5, 15, 25]
    assert foreign.bbmdRegistrationStatus == 0
    assert foreign._registration_event.is_set()


async def test_unrelated_result_ignored(foreign_device):
    """
    While the device is registered, two BVLC-Results arrive that are not
    replies to a registration request:

    - a Register-Foreign-Device NAK from a station that isn't the BBMD, and
    - a Write-Broadcast-Distribution-Table NAK (0x0010) from the BBMD, which
      answers some other request (for example from the BVLL service element
      sharing the stack).

    Neither one can change the registration. Before the fix, any
    BVLC-Result was treated as the registration reply. It cleared the
    renewal timer reference (before the source was even checked) and
    overwrote `bbmdRegistrationStatus`, so a stray Result could mark a
    working registration as failed and start dropping broadcasts. The
    renewal that was already scheduled still fired, but its acknowledgement
    was then ignored as unsolicited.

    After the fix the status stays 0 and the renewal timing is unchanged.
    """
    foreign, bbmd, clock = foreign_device

    foreign.register(BBMD_ADDRESS, TTL)
    await clock.advance(1)
    await bbmd.reply(REGISTER_FOREIGN_DEVICE_NAK, source=OTHER_ADDRESS)
    await bbmd.reply(WRITE_BDT_NAK)
    assert foreign.bbmdRegistrationStatus == 0
    assert foreign._registration_event.is_set()

    await clock.advance(30)
    assert bbmd.request_times() == [0, 10, 20, 30]
    assert foreign.bbmdRegistrationStatus == 0


async def test_dbtn_nak_triggers_reregistration(foreign_device):
    """
    The BBMD answers a Distribute-Broadcast-To-Network with a NAK (0x0060).
    By J.4.5 this means the BBMD has no foreign device table entry for this
    device, for example because the BBMD restarted and lost its table.

    Waiting for the next scheduled renewal would leave broadcasts broken
    for up to a full TTL. Instead the device registers again right away
    (here at t=1). After that the renewal schedule restarts from the new
    acknowledgement (11, 21). The NAK doesn't change
    `bbmdRegistrationStatus`, because it isn't a reply to a registration
    request.
    """
    foreign, bbmd, clock = foreign_device

    foreign.register(BBMD_ADDRESS, TTL)
    await clock.advance(1)
    await bbmd.reply(DISTRIBUTE_BROADCAST_TO_NETWORK_NAK)
    await clock.advance(21)

    assert bbmd.request_times() == [0, 1, 11, 21]
    assert foreign.bbmdRegistrationStatus == 0


async def test_dbtn_nak_while_pending_does_not_add_request(foreign_device):
    """
    The same NAK as in the test above, but it arrives while a registration
    request is already outstanding (the renewal at t=10 hasn't been
    answered).

    A retry is already scheduled for t=15, so the NAK must not send another
    request. If it did, every broadcast NAKed during an outage would add
    another request. The only requests are the renewal at 10 and the normal
    retry at 15.
    """
    foreign, bbmd, clock = foreign_device
    bbmd.policy = lambda n: SUCCESSFUL_COMPLETION if n in (1, 3) else None

    foreign.register(BBMD_ADDRESS, TTL)
    await clock.advance(11)
    await bbmd.reply(DISTRIBUTE_BROADCAST_TO_NETWORK_NAK)
    await clock.advance(5)

    assert bbmd.request_times() == [0, 10, 15]
    assert foreign.bbmdRegistrationStatus == 0


async def test_expiry_keeps_retrying(foreign_device):
    """
    The device registers at t=0, and then the BBMD goes silent.

    The renewal at t=10 isn't answered, so the device retries every 5
    seconds (15, 20, ... 40). The BBMD drops the entry TTL + 30 seconds after
    the last acknowledgement (J.5.2.3), so at t=40 the device knows the
    registration has expired. The status goes back to "in process" (-1), and
    the registration event is cleared so that broadcasts wait or are dropped
    instead of being sent to a BBMD that would NAK them.

    The device must keep trying. `register()` says registration continues
    until `unregister()` is called. Before the fix, expiry set the status to
    "unregistered" (-2) and cancelled every timer, so a BBMD outage longer
    than 30 seconds left the device unregistered until the application was
    restarted.

    After the fix the retries continue at 45. When the BBMD comes back and
    acknowledges that request, the device is registered again and renews
    at 55.
    """
    foreign, bbmd, clock = foreign_device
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


async def test_unregister_stops_everything(foreign_device):
    """
    `unregister()` sends one Register-Foreign-Device with a time-to-live of
    zero (which tells the BBMD to drop the entry right away). After that,
    no timer may send anything else: no renewal, no retry, and no
    re-registration after an "expiry".
    """
    foreign, bbmd, clock = foreign_device

    foreign.register(BBMD_ADDRESS, TTL)
    await clock.advance(1)
    foreign.unregister()
    await clock.advance(120)

    assert bbmd.requests == [(0, TTL), (1, 0)]
    assert foreign.bbmdRegistrationStatus == -2
    assert not foreign._registration_event.is_set()
    assert not any(isinstance(pdu, DistributeBroadcastToNetwork) for pdu in bbmd.other)
