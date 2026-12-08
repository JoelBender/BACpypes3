"""
Test Update Device Info
-----------------------

When a confirmed request arrives with the segmented-response-accepted bit set
and the cached device information says the client cannot receive segments, the
server segmentation state machine upgrades the record and hands it back to the
cache through the (async) update_device_info() method.  A cache that stores
records somewhere else must see that call (see issue #21).
"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional, Union
from unittest.mock import AsyncMock, MagicMock

import pytest

from bacpypes3.apdu import ConfirmedRequestPDU
from bacpypes3.app import DeviceInfo, DeviceInfoCache
from bacpypes3.appservice import ServerSSM
from bacpypes3.basetypes import Segmentation
from bacpypes3.debugging import ModuleLogger
from bacpypes3.pdu import Address

# some debugging
_debug = 0
_log = ModuleLogger(globals())

CLIENT = Address("1.2.3.4")


class ExternalDeviceInfoCache(DeviceInfoCache):
    """
    Stands in for a cache backed by something like redis: every lookup returns
    a fresh copy, so changes only stick if update_device_info() saves them.
    """

    def __init__(self) -> None:
        super().__init__()
        self.store: Dict[Address, DeviceInfo] = {}
        self.updates: List[DeviceInfo] = []

    async def get_device_info(self, addr: Union[Address, int]) -> Optional[DeviceInfo]:
        device_info = self.store.get(addr)
        if device_info is None:
            return None
        return DeviceInfo(**vars(device_info))

    async def update_device_info(self, device_info: DeviceInfo) -> None:
        self.updates.append(device_info)
        self.store[device_info.device_address] = DeviceInfo(**vars(device_info))


def make_server_ssm(cache: DeviceInfoCache) -> ServerSSM:
    sap = MagicMock()
    sap.device_object = None
    sap.device_info_cache = cache
    sap.numberOfApduRetries = 3
    sap.apduTimeout = 3000
    sap.segmentationSupported = Segmentation.segmentedBoth
    sap.segmentTimeout = 1500
    sap.maxSegmentsAccepted = 16
    sap.maxApduLengthAccepted = 1024
    sap.proposedWindowSize = 2
    sap.applicationTimeout = 3000
    sap.sap_request = AsyncMock()
    sap.sap_response = AsyncMock()

    ssm = ServerSSM(sap, CLIENT)
    ssm.request = AsyncMock()
    ssm.response = AsyncMock()
    return ssm


def make_request(segmented_response_accepted: bool) -> ConfirmedRequestPDU:
    apdu = ConfirmedRequestPDU(12)
    apdu.apduInvokeID = 1
    apdu.apduSeg = False
    apdu.apduSA = segmented_response_accepted
    apdu.apduMaxResp = 5  # 1476
    apdu.apduMaxSegs = 0
    apdu.pduSource = CLIENT
    return apdu


@pytest.mark.parametrize(
    "cached, expected",
    [
        (Segmentation.noSegmentation, Segmentation.segmentedReceive),
        (Segmentation.segmentedTransmit, Segmentation.segmentedBoth),
    ],
)
async def test_custom_cache_receives_update(cached, expected):
    cache = ExternalDeviceInfoCache()
    cache.store[CLIENT] = DeviceInfo(10, CLIENT, segmentation_supported=cached)

    ssm = make_server_ssm(cache)
    try:
        await ssm.idle(make_request(segmented_response_accepted=True))
    finally:
        ssm.stop_timer()

    assert len(cache.updates) == 1
    assert cache.store[CLIENT].segmentation_supported == expected

    # nothing leaked into the base class dictionaries
    assert cache.address_cache == {}
    assert cache.instance_cache == {}


@pytest.mark.parametrize(
    "cached, segmented_response_accepted",
    [
        (Segmentation.noSegmentation, False),
        (Segmentation.segmentedReceive, True),
        (Segmentation.segmentedBoth, True),
    ],
)
async def test_no_update_needed(cached, segmented_response_accepted):
    cache = ExternalDeviceInfoCache()
    cache.store[CLIENT] = DeviceInfo(10, CLIENT, segmentation_supported=cached)

    ssm = make_server_ssm(cache)
    try:
        await ssm.idle(make_request(segmented_response_accepted))
    finally:
        ssm.stop_timer()

    assert cache.updates == []
    assert cache.store[CLIENT].segmentation_supported == cached


async def test_default_cache_update(caplog):
    cache = DeviceInfoCache()
    device_info = DeviceInfo(10, CLIENT)

    with caplog.at_level(logging.INFO, logger="bacpypes3.app.DeviceInfoCache"):
        # empty cache, nothing to report
        await cache.update_device_info(device_info)
        assert cache.address_cache[CLIENT] is device_info
        assert cache.instance_cache[10] is device_info

        # same record already cached, nothing to report
        await cache.update_device_info(device_info)
        assert caplog.records == []

        # a different record replaced the cached one, report it
        replacement = DeviceInfo(10, CLIENT)
        await cache.update_device_info(replacement)
        assert len(caplog.records) == 1
        assert cache.address_cache[CLIENT] is replacement
        assert cache.instance_cache[10] is replacement
