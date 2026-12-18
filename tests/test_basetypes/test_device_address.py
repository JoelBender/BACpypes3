"""
Test DeviceAddress
------------------

Regression tests for #25: a Recipient (or any other DeviceAddress) can be
given as any kind of station or broadcast address, a MAC address on the
local network, or a (network number, MAC address) pair, and encodes and
decodes to the same network number and MAC address.
"""

import pytest

from bacpypes3.basetypes import DeviceAddress, Recipient
from bacpypes3.pdu import Address

IP_MAC = b"\x06\x07\x08\x09\xba\xc0"


@pytest.mark.parametrize(
    "address, network_number, mac_address",
    [
        (b"\x14", 0, b"\x14"),
        (bytearray(b"\x14"), 0, b"\x14"),
        ("6.7.8.9", 0, IP_MAC),
        (Address("6.7.8.9"), 0, IP_MAC),
        (Address("5:6.7.8.9"), 5, IP_MAC),
        (Address("5:20"), 5, b"\x14"),
        (Address("*"), 0, b""),
        (Address("5:*"), 5, b""),
        ((0, b"\x48\xe7\xda\x95\x94\x63"), 0, b"\x48\xe7\xda\x95\x94\x63"),
        ((5, b"\x14"), 5, b"\x14"),
        (DeviceAddress("10:11"), 10, b"\x0b"),
        (DeviceAddress(networkNumber=12, macAddress=b"\x0d"), 12, b"\x0d"),
    ],
)
def test_recipient_address(address, network_number, mac_address):
    recipient = Recipient(address=address)
    assert recipient.address.networkNumber == network_number
    assert recipient.address.macAddress == mac_address

    decoded = Recipient.decode(recipient.encode())
    assert decoded.address.networkNumber == network_number
    assert decoded.address.macAddress == mac_address


def test_bytes_keeps_a_network_number():
    address = DeviceAddress(b"\x14", networkNumber=5)
    assert address.networkNumber == 5
    assert address.macAddress == b"\x14"


@pytest.mark.parametrize(
    "address, error",
    [
        ((1, 2, 3), TypeError),
        (("6.7.8.9", 47808), TypeError),
        ((5, "20"), TypeError),
        (12, TypeError),
        (Address("*:*"), ValueError),
    ],
)
def test_recipient_address_errors(address, error):
    with pytest.raises(error):
        Recipient(address=address)
