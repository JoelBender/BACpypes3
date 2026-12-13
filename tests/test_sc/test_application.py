"""
Test BACnet/SC Application Wiring
---------------------------------

A secure-connect Network Port object added to an Application builds an
SCNodeLinkLayer.  The VMAC and device UUID must be stable, so generated values
are written back to the objects, and a new VMAC after a collision updates the
network port and the network adapter.
"""

from __future__ import annotations

import asyncio
import logging
import uuid

import pytest

import bacpypes3.sc.tls
from bacpypes3.app import Application
from bacpypes3.argparse import SimpleArgumentParser
from bacpypes3.basetypes import NetworkType
from bacpypes3.debugging import ModuleLogger
from bacpypes3.local.device import DeviceObject
from bacpypes3.local.networkport import NetworkPortObject
from bacpypes3.pdu import SecureConnectAddress
from bacpypes3.primitivedata import ObjectIdentifier
from bacpypes3.sc.link import SCNodeLinkLayer
from bacpypes3.settings import settings

# some debugging
_debug = 0
_log = ModuleLogger(globals())

VMAC = SecureConnectAddress(b"\x12\x34\x56\x78\x9a\xbc")
DEVICE_UUID = uuid.UUID("01234567-89ab-cdef-0123-456789abcdef")


@pytest.fixture(autouse=True)
def no_hub_connection(monkeypatch):
    """Build the link layer but don't start connecting to the hub."""
    monkeypatch.setattr(SCNodeLinkLayer, "start", lambda self: None)


def make_device(**kwargs) -> DeviceObject:
    return DeviceObject(
        objectIdentifier=("device", 1),
        objectName="dev",
        vendorIdentifier=999,
        **kwargs,
    )


def make_port(*args, **kwargs) -> NetworkPortObject:
    port = NetworkPortObject(
        *args,
        objectIdentifier=("network-port", 1),
        objectName="sc",
        scPrimaryHubUri="wss://hub.example.org/",
        **kwargs,
    )
    port._ssl_context = object()
    return port


async def test_configured_vmac_and_uuid(caplog):
    port = make_port(VMAC)
    with caplog.at_level(logging.WARNING):
        app = Application.from_object_list(
            [make_device(deviceUUID=DEVICE_UUID.bytes), port]
        )
    assert not caplog.records

    link_layer = app.link_layers[port.objectIdentifier]
    assert isinstance(link_layer, SCNodeLinkLayer)
    assert link_layer.local_vmac == VMAC
    assert link_layer.connector.device_uuid == DEVICE_UUID
    assert app.nsap.local_adapter.adapterAddr == VMAC

    app.close()


async def test_generated_vmac_and_uuid_written_back(caplog):
    device = make_device()

    # a port with no VMAC, as if it was left out of the configuration
    port = make_port(VMAC)
    object.__setattr__(port, "macAddress", None)
    assert not port.macAddress

    with caplog.at_level(logging.WARNING):
        app = Application.from_object_list([device, port])
    messages = [record.getMessage() for record in caplog.records]
    assert any("no macAddress" in message for message in messages)
    assert any("no deviceUUID" in message for message in messages)

    link_layer = app.link_layers[port.objectIdentifier]

    # the generated values are on the objects so they can be saved
    assert bytes(port.macAddress) == link_layer.local_vmac.addrAddr
    assert bytes(port.macAddress)[0] & 0x0F == 0x02
    assert uuid.UUID(bytes=bytes(device.deviceUUID)) == link_layer.connector.device_uuid

    app.close()


async def test_device_object_first():
    # from_object_list() finds the device object first, add_object() doesn't
    app = Application()
    with pytest.raises(RuntimeError, match="device object"):
        app.add_object(make_port(VMAC))
    app.close()


async def test_vmac_change_updates_port_and_adapter():
    port = make_port(VMAC)
    app = Application.from_object_list(
        [make_device(deviceUUID=DEVICE_UUID.bytes), port]
    )
    link_layer = app.link_layers[port.objectIdentifier]

    # the connector picked a new VMAC after a collision
    new_vmac = SecureConnectAddress(b"\x22\x00\x00\x00\x00\x01")
    link_layer.connector.on_vmac_change(new_vmac)

    assert link_layer.local_vmac == new_vmac
    assert bytes(port.macAddress) == new_vmac.addrAddr
    assert app.nsap.local_adapter.adapterAddr == new_vmac

    app.close()


async def test_network_port_timing(caplog):
    """The connector timeouts and message lengths come from the network port
    (Clauses AB.6.1 to AB.6.3)."""
    port = make_port(
        VMAC,
        scMinimumReconnectTime=5,
        scMaximumReconnectTime=120,
        scConnectWaitTimeout=20,
        scDisconnectWaitTimeout=4,
        scHeartbeatTimeout=60,
        maxBvlcLengthAccepted=1600,
        maxNpduLengthAccepted=1497,
    )
    with caplog.at_level(logging.WARNING):
        app = Application.from_object_list(
            [make_device(deviceUUID=DEVICE_UUID.bytes), port]
        )
    assert not caplog.records

    connector = app.link_layers[port.objectIdentifier].connector
    assert connector.minimum_reconnect_time == 5
    assert connector.maximum_reconnect_time == 120
    assert connector.connect_wait_timeout == 20
    assert connector.disconnect_wait_timeout == 4
    assert connector.heartbeat_timeout == 60
    assert connector.maximum_bvlc_length == 1600
    assert connector.maximum_npdu_length == 1497

    app.close()


async def test_network_port_timing_limited(caplog):
    """Values outside the required ranges are limited with a warning."""
    port = make_port(
        VMAC,
        scMinimumReconnectTime=1,
        scMaximumReconnectTime=900,
        scConnectWaitTimeout=1000,
        scHeartbeatTimeout=1,
    )
    with caplog.at_level(logging.WARNING):
        app = Application.from_object_list(
            [make_device(deviceUUID=DEVICE_UUID.bytes), port]
        )
    assert len(caplog.records) == 4

    connector = app.link_layers[port.objectIdentifier].connector
    assert connector.minimum_reconnect_time == 2
    assert connector.maximum_reconnect_time == 600
    assert connector.connect_wait_timeout == 300
    assert connector.heartbeat_timeout == 3

    app.close()


async def test_maximum_below_minimum_reconnect_time(caplog):
    from bacpypes3.sc.link import connector_options

    port = make_port(VMAC, scMinimumReconnectTime=30, scMaximumReconnectTime=10)
    with caplog.at_level(logging.WARNING):
        options = connector_options(port)
    assert options == {"minimum_reconnect_time": 30, "maximum_reconnect_time": 30}
    assert len(caplog.records) == 1


async def test_network_port_timing_unset():
    """Nothing configured, the connector defaults apply."""
    from bacpypes3.sc.link import connector_options

    assert connector_options(make_port(VMAC)) == {}


# required for a SECURE_CONNECT network port (Clause 12.56, Table 12-71.8),
# other than the certificate files that wait for File objects
REQUIRED_PROPERTIES = (
    "networkNumber",
    "networkNumberQuality",
    "apduLength",
    "macAddress",
    "maxBvlcLengthAccepted",
    "maxNpduLengthAccepted",
    "scPrimaryHubUri",
    "scFailoverHubUri",
    "scMinimumReconnectTime",
    "scMaximumReconnectTime",
    "scConnectWaitTimeout",
    "scDisconnectWaitTimeout",
    "scHeartbeatTimeout",
    "scHubConnectorState",
)


async def test_required_properties_present():
    """Unconfigured values show the connector defaults in use."""
    device = make_device(deviceUUID=DEVICE_UUID.bytes)
    port = make_port(VMAC)
    app = Application.from_object_list([device, port])

    missing = [name for name in REQUIRED_PROPERTIES if getattr(port, name) is None]
    assert missing == []

    connector = app.link_layers[port.objectIdentifier].connector
    assert port.maxBvlcLengthAccepted == connector.maximum_bvlc_length
    assert port.maxNpduLengthAccepted == connector.maximum_npdu_length
    assert port.scMinimumReconnectTime == connector.minimum_reconnect_time
    assert port.scMaximumReconnectTime == connector.maximum_reconnect_time
    assert port.scConnectWaitTimeout == connector.connect_wait_timeout
    assert port.scDisconnectWaitTimeout == connector.disconnect_wait_timeout
    assert port.scHeartbeatTimeout == connector.heartbeat_timeout
    assert port.scFailoverHubUri == ""
    assert port.apduLength == device.maxApduLengthAccepted

    app.close()


async def test_limited_values_written_back(caplog):
    port = make_port(
        VMAC,
        scHeartbeatTimeout=1,
        scFailoverHubUri="wss://failover.example.org/",
        apduLength=480,
    )
    with caplog.at_level(logging.WARNING):
        app = Application.from_object_list(
            [make_device(deviceUUID=DEVICE_UUID.bytes), port]
        )

    assert port.scHeartbeatTimeout == 3
    assert port.scFailoverHubUri == "wss://failover.example.org/"
    # configured, left alone
    assert port.apduLength == 480

    app.close()


@pytest.mark.parametrize("vmac", ["000000000000", "ffffffffffff"])
async def test_invalid_vmac_rejected(vmac):
    """The reserved VMACs are not valid for a device (Clause H.7.3)."""
    port = make_port(VMAC)
    port.macAddress = bytes.fromhex(vmac)
    with pytest.raises(RuntimeError, match="not a valid VMAC"):
        Application.from_object_list([make_device(deviceUUID=DEVICE_UUID.bytes), port])


async def test_async_close_runs(monkeypatch):
    closed = []

    async def close(self):
        closed.append(self)

    monkeypatch.setattr(SCNodeLinkLayer, "close", close)

    port = make_port(VMAC)
    app = Application.from_object_list(
        [make_device(deviceUUID=DEVICE_UUID.bytes), port]
    )
    link_layer = app.link_layers[port.objectIdentifier]

    # deleting the port closes its link layer
    app.delete_object(port)
    assert port.objectIdentifier not in app.link_layers
    assert len(app._closing_tasks) == 1

    # the task runs, then its done callback forgets it
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert closed == [link_layer]
    assert not app._closing_tasks

    # so does closing the application
    port = make_port(VMAC)
    app = Application.from_object_list(
        [make_device(deviceUUID=DEVICE_UUID.bytes), port]
    )
    link_layer = app.link_layers[port.objectIdentifier]
    app.close()
    await asyncio.sleep(0)
    assert closed[-1] is link_layer


@pytest.fixture
def sc_settings(monkeypatch):
    """Restore the BACnet/SC credential settings after the test."""
    for name in (
        "sc_operational_certificate",
        "sc_private_key",
        "sc_issuer_certificates",
    ):
        monkeypatch.setitem(settings, name, "")
    return settings


@pytest.fixture
def ssl_contexts(monkeypatch):
    """Capture the create_ssl_context() calls rather than reading files."""
    calls = []

    def create_ssl_context(*args, **kwargs):
        calls.append(args)
        return object()

    monkeypatch.setattr(bacpypes3.sc.tls, "create_ssl_context", create_ssl_context)
    return calls


async def test_credentials_from_settings(sc_settings, ssl_contexts):
    sc_settings.sc_operational_certificate = "node.pem"
    sc_settings.sc_private_key = "node.key"
    sc_settings.sc_issuer_certificates = "ca.pem"

    port = make_port(VMAC)
    del port._ssl_context
    app = Application.from_object_list(
        [make_device(deviceUUID=DEVICE_UUID.bytes), port]
    )

    assert ssl_contexts == [("node.pem", "node.key", "ca.pem")]
    app.close()


async def test_credentials_required(sc_settings, ssl_contexts):
    sc_settings.sc_operational_certificate = "node.pem"

    port = make_port(VMAC)
    del port._ssl_context
    with pytest.raises(RuntimeError, match="--sc-cert"):
        Application.from_object_list([make_device(deviceUUID=DEVICE_UUID.bytes), port])
    assert ssl_contexts == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"scPrimaryHubUri": "ws://hub.example.org/"},
        {"scPrimaryHubUri": "wss://hub.example.org/", "scFailoverHubUri": "hub:443"},
    ],
)
async def test_wss_required(kwargs):
    port = NetworkPortObject(
        VMAC, objectIdentifier=("network-port", 1), objectName="sc", **kwargs
    )
    port._ssl_context = object()
    with pytest.raises(ValueError, match="wss"):
        Application.from_object_list([make_device(deviceUUID=DEVICE_UUID.bytes), port])


async def test_from_args(sc_settings, ssl_contexts):
    args = SimpleArgumentParser().parse_args(
        [
            "--instance",
            "3456",
            "--sc-hub",
            "wss://primary.example.org/",
            "--sc-failover",
            "wss://failover.example.org/",
            "--sc-vmac",
            "0x123456789abc",
            "--sc-uuid",
            str(DEVICE_UUID),
            "--sc-cert",
            "node.pem",
            "--sc-key",
            "node.key",
            "--sc-ca",
            "ca.pem",
        ]
    )
    assert sc_settings.sc_operational_certificate == "node.pem"

    app = Application.from_args(args)
    port = app.get_object_id(ObjectIdentifier("network-port,1"))
    link_layer = app.link_layers[port.objectIdentifier]

    assert port.networkType == NetworkType.secureConnect
    assert str(port.scPrimaryHubUri) == "wss://primary.example.org/"
    assert str(port.scFailoverHubUri) == "wss://failover.example.org/"
    assert link_layer.local_vmac == VMAC
    assert link_layer.connector.device_uuid == DEVICE_UUID
    assert link_layer.connector._uris == [
        "wss://primary.example.org/",
        "wss://failover.example.org/",
    ]
    assert ssl_contexts == [("node.pem", "node.key", "ca.pem")]

    app.close()


def test_args_sc_and_foreign():
    with pytest.raises(RuntimeError, match="BACnet/SC"):
        SimpleArgumentParser().parse_args(
            ["--sc-hub", "wss://hub.example.org/", "--foreign", "10.0.0.1"]
        )


#
#   File objects with the credentials (Clause 12.56)
#


def pem(path):
    with open(path) as file:
        return file.read()


def sc_json(pki, **port):
    """A device, a secure-connect network port and its File objects as JSON,
    the File objects listed after the port they belong to."""
    return [
        {
            "object-identifier": "device,1",
            "object-name": "dev",
            "vendor-identifier": 999,
            "device-uuid": DEVICE_UUID.hex,
        },
        {
            "object-identifier": "network-port,1",
            "object-name": "sc",
            "network-type": "secure-connect",
            "protocol-level": "bacnet-application",
            "network-number": 0,
            "network-number-quality": "unknown",
            "mac-address": VMAC.addrAddr.hex(),
            "sc-primary-hub-uri": "wss://localhost:4443/",
            "operational-certificate-file": "file,1",
            "issuer-certificate-files": ["file,2", "file,3"],
            "certificate-signing-request-file": "file,4",
            **port,
        },
        {
            "object-identifier": "file,1",
            "object-name": "certificate",
            "file-data": pem(pki["node.pem"]).splitlines(),
        },
        {
            "object-identifier": "file,2",
            "object-name": "issuer 1",
            "file-data": pem(pki["int.pem"]),
        },
        {"object-identifier": "file,3", "object-name": "issuer 2", "file-data": []},
        {"object-identifier": "file,4", "object-name": "csr"},
    ]


async def test_file_objects_from_json(pki, sc_settings):
    from bacpypes3.local.file import FileObject

    sc_settings.sc_private_key = pki["node-key.pem"]
    app = Application.from_json(sc_json(pki))

    certificate = app.get_object_id(ObjectIdentifier("file,1"))
    assert isinstance(certificate, FileObject)
    assert certificate.data == pem(pki["node.pem"]).encode()
    assert certificate.fileSize == len(certificate.data)
    assert app.get_object_id(ObjectIdentifier("file,2")).data == (
        pem(pki["int.pem"]).encode()
    )
    for objid in ("file,3", "file,4"):
        empty = app.get_object_id(ObjectIdentifier(objid))
        assert empty.data == b""
        assert empty.fileSize == 0

    app.close()


async def test_credentials_from_file_objects(pki, sc_settings):
    import ssl

    sc_settings.sc_private_key = pki["node-key.pem"]
    app = Application.from_json(sc_json(pki))

    ssl_context = app.link_layers[
        ObjectIdentifier("network-port,1")
    ].connector.ssl_context
    assert isinstance(ssl_context, ssl.SSLContext)

    # only the configured issuer, not the system certificate store
    issuers = ssl_context.get_ca_certs(binary_form=True)
    assert issuers == [ssl.PEM_cert_to_DER_cert(pem(pki["int.pem"]))]
    app.close()


async def test_file_objects_need_private_key(pki, sc_settings):
    with pytest.raises(RuntimeError, match="private key"):
        Application.from_json(sc_json(pki))


async def test_missing_file_object(pki, sc_settings):
    sc_settings.sc_private_key = pki["node-key.pem"]
    objects = [obj for obj in sc_json(pki) if obj["object-identifier"] != "file,1"]
    with pytest.raises(RuntimeError, match="no local File object"):
        Application.from_json(objects)


async def test_hub_function_enabled(pki, sc_settings):
    from bacpypes3.basetypes import SCConnectionState, SCHubFunctionConnection

    sc_settings.sc_private_key = pki["node-key.pem"]
    app = Application.from_json(
        sc_json(
            pki,
            **{
                "sc-hub-function-enable": True,
                "sc-hub-function-binding": "localhost:4443",
            },
        )
    )
    port = app.get_object_id(ObjectIdentifier("network-port,1"))
    hub_function = app.link_layers[port.objectIdentifier].hub_function
    assert hub_function is not None
    assert (hub_function.host, hub_function.port) == ("localhost", 4443)
    assert hub_function.local_vmac() == VMAC
    assert hub_function.device_uuid == DEVICE_UUID

    # required with the hub function (Table 12-71.8)
    assert list(port.scHubFunctionAcceptUris) == []
    assert list(port.scHubFunctionConnectionStatus) == []
    assert list(port.scFailedConnectionRequests) == []

    # status changes reach the properties
    hub_function.on_status_change(
        [
            SCHubFunctionConnection(
                connectionState=SCConnectionState.connected,
                peerVMAC=b"\x02" * 6,
                peerUUID=b"\x01" * 16,
            )
        ],
        [],
    )
    assert len(port.scHubFunctionConnectionStatus) == 1
    app.close()


async def test_hub_function_needs_binding(pki, sc_settings):
    sc_settings.sc_private_key = pki["node-key.pem"]
    with pytest.raises(RuntimeError, match="binding"):
        Application.from_json(sc_json(pki, **{"sc-hub-function-enable": True}))


#
#   Direct connections (Clause 12.56, Table 12-71.8)
#


async def test_no_direct_connections(pki, sc_settings):
    sc_settings.sc_private_key = pki["node-key.pem"]
    app = Application.from_json(sc_json(pki))
    port = app.get_object_id(ObjectIdentifier("network-port,1"))
    assert app.link_layers[port.objectIdentifier].switch is None

    # absent if the port does not support direct connections
    assert port.scDirectConnectInitiateEnable is None
    assert port.scDirectConnectAcceptEnable is None
    assert port.scDirectConnectConnectionStatus is None
    app.close()


async def test_direct_connect_initiate(pki, sc_settings):
    sc_settings.sc_private_key = pki["node-key.pem"]
    app = Application.from_json(
        sc_json(pki, **{"sc-direct-connect-initiate-enable": True})
    )
    port = app.get_object_id(ObjectIdentifier("network-port,1"))
    switch = app.link_layers[port.objectIdentifier].switch
    assert switch is not None
    assert switch.initiate_enabled and not switch.accept_enabled
    assert switch.acceptor is None

    # present if the port supports direct connections
    assert port.scDirectConnectAcceptEnable is not None
    assert not port.scDirectConnectAcceptEnable
    assert list(port.scDirectConnectAcceptUris) == []
    assert list(port.scDirectConnectConnectionStatus) == []
    app.close()


async def test_direct_connect_accept(pki, sc_settings):
    from bacpypes3.basetypes import SCConnectionState, SCDirectConnection

    sc_settings.sc_private_key = pki["node-key.pem"]
    app = Application.from_json(
        sc_json(
            pki,
            **{
                "sc-direct-connect-initiate-enable": False,
                "sc-direct-connect-accept-enable": True,
                "sc-direct-connect-binding": "localhost:4444",
                "sc-direct-connect-accept-uris": ["wss://localhost:4444/"],
            },
        )
    )
    port = app.get_object_id(ObjectIdentifier("network-port,1"))
    link_layer = app.link_layers[port.objectIdentifier]
    switch = link_layer.switch
    assert switch.accept_enabled and not switch.initiate_enabled
    assert (switch.acceptor.host, switch.acceptor.port) == ("localhost", 4444)

    # the hub connector advertises the URIs for Address-Resolution
    assert link_layer.connector._accept_uris() == ["wss://localhost:4444/"]
    assert list(port.scFailedConnectionRequests) == []

    # status changes reach the properties
    switch.on_status_change(
        [
            SCDirectConnection(
                uri="",
                connectionState=SCConnectionState.connected,
                peerVMAC=b"\x02" * 6,
                peerUUID=b"\x01" * 16,
            )
        ],
        [],
    )
    assert len(port.scDirectConnectConnectionStatus) == 1
    app.close()


async def test_direct_connect_accept_needs_binding(pki, sc_settings):
    sc_settings.sc_private_key = pki["node-key.pem"]
    with pytest.raises(RuntimeError, match="direct connections"):
        Application.from_json(sc_json(pki, **{"sc-direct-connect-accept-enable": True}))
