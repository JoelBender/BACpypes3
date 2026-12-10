"""
BDTEntry.address
----------------

The socket address of a BDT entry keeps the port of the BBMD, also
when the entry has a broadcast mask (directed broadcast distribution).
"""

import pytest

from bacpypes3.basetypes import BDTEntry, HostNPort


@pytest.mark.parametrize(
    "arg, addr_tuple, broadcast_tuple",
    [
        ("10.0.0.10", ("10.0.0.10", 47808), ("10.0.0.10", 47808)),
        ("10.0.0.10:47809", ("10.0.0.10", 47809), ("10.0.0.10", 47809)),
        ("10.0.0.10/24", ("10.0.0.10", 47808), ("10.0.0.255", 47808)),
        ("10.0.0.10/24:47809", ("10.0.0.10", 47809), ("10.0.0.255", 47809)),
        ("10.0.0.10/16:47810", ("10.0.0.10", 47810), ("10.0.255.255", 47810)),
    ],
)
def test_bdt_entry_address(arg, addr_tuple, broadcast_tuple) -> None:
    entry = BDTEntry(arg)
    assert entry.bbmdAddress.port == addr_tuple[1]

    address = entry.address
    assert address.addrTuple == addr_tuple
    assert address.addrBroadcastTuple == broadcast_tuple


def test_bdt_entry_address_from_fields() -> None:
    """The same applies to an entry built from its fields, as when it is
    read from a Network Port object or decoded from the wire."""
    entry = BDTEntry(
        bbmdAddress=HostNPort("10.0.0.10:47809"),
        broadcastMask=b"\xff\xff\xff\x00",
    )

    address = entry.address
    assert address.addrTuple == ("10.0.0.10", 47809)
    assert address.addrBroadcastTuple == ("10.0.0.255", 47809)
