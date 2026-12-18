#!/usr/bin/env python

"""
Test replacing an operational certificate over BACnet/SC
--------------------------------------------------------

Clause 19.8.3.2 with a sample hub and node: the hub's application is
"device A", it writes GENERATE_CSR_FILE to the node's Network Port, reads
the CSR with AtomicReadFile, has it signed by a new CA, and writes the
certificates with AtomicWriteFile, which sets Changes_Pending.  Then
ReinitializeDevice ACTIVATE_CHANGES checks the certificate, swaps in the new
key, and the node connects to the hub again with its new certificate.  The
hub's own new issuer is activated with the activate_changes() API.
"""

import asyncio
import glob
import os
import shutil

import pytest

x509 = pytest.importorskip("cryptography.x509")

from bacpypes3.apdu import ErrorRejectAbortNack
from bacpypes3.basetypes import (
    ErrorClass,
    ErrorCode,
    NetworkPortCommand,
    PropertyIdentifier,
)
from bacpypes3.primitivedata import ObjectIdentifier
from bacpypes3.sc.certificate import (
    CertificateError,
    certificate_pem,
    certificate_signing_request,
    csr_subject,
    generate_private_key,
    identity_uris,
    load_private_key,
)

from .test_hub_connector import wait_for
from .test_hub_function import (  # noqa: F401 (the samples fixture)
    SAMPLES,
    close_apps,
    load_sample,
    load_sample_module,
    sample_app,
    samples,
    sc_link_layer,
)


@pytest.fixture
def copy(tmp_path):
    """A copy of the sample JSON and PEM files, the keys are replaced."""
    for pattern in ("*.json", "*.pem"):
        for path in glob.glob(os.path.join(SAMPLES, pattern)):
            shutil.copy(path, tmp_path)
    return tmp_path


async def write_file(client, address, objid, data):
    """Replace the file data of a remote stream access File object."""
    await client.write_property(address, objid, "file-size", 0)
    assert await client.write_stream(address, objid, 0, data) == 0


async def validate(client, address):
    """Write VALIDATE_CHANGES and read Command_Validation_Result."""
    await client.write_property(
        address, "network-port,1", "command", "validate-changes"
    )
    return await client.read_property(
        address, "network-port,1", "command-validation-result"
    )


async def test_replace_operational_certificate(monkeypatch, samples, copy):
    cari = load_sample_module("cari.py")
    ca, ca_key = cari.make_ca(30)
    ca_pem = certificate_pem(ca)
    node_key = copy / "node-key.pem"
    old_key = node_key.read_bytes()

    apps = []
    try:
        hub_app = sample_app(
            monkeypatch, *load_sample("sc-hub.json", samples, directory=copy)
        )
        apps.append(hub_app)
        hub_link_layer = sc_link_layer(hub_app)
        await asyncio.wait_for(hub_link_layer.hub_function.listening.wait(), 5)

        node_app = sample_app(
            monkeypatch, *load_sample("sc-node.json", samples, directory=copy)
        )
        apps.append(node_app)
        node_link_layer = sc_link_layer(node_app)
        node_port = node_app.get_object_id(ObjectIdentifier("network-port,1"))
        old_context = node_link_layer.connector.ssl_context
        node_files = {
            name: node_app.get_object_id(ObjectIdentifier(name))
            for name in ("file,1", "file,2", "file,3")
        }
        original = {name: f.data for name, f in node_files.items()}
        await asyncio.wait_for(node_link_layer.connector.connected.wait(), 5)

        # the node supports the command, Command is present
        assert node_port.command == NetworkPortCommand.idle
        assert not node_port.changesPending

        (i_am,) = await hub_app.who_is(991, 991)
        node = i_am.pduSource

        # 1. GENERATE_CSR_FILE, the new key waits next to the one in use
        await hub_app.write_property(
            node, "network-port,1", "command", "generate-csr-file"
        )
        assert node_port.command == NetworkPortCommand.idle
        assert not node_port.changesPending
        assert (copy / "node-key.pem.pending").exists()
        assert node_key.read_bytes() == old_key

        # 2. upload the CSR, it has the subject of the active certificate
        end_of_file, _, csr_pem = await hub_app.read_stream(node, "file,4", 0, 4096)
        assert end_of_file
        csr = x509.load_pem_x509_csr(bytes(csr_pem))
        active = x509.load_pem_x509_certificate((copy / "node.pem").read_bytes())
        assert csr.subject == active.subject

        # 3. the CA signs it
        certificate = certificate_pem(cari.issue(csr, "bacnet://991", ca, ca_key, 30))

        # the hub trusts the new CA too, before the node uses it
        hub_issuer = hub_app.get_object_id(ObjectIdentifier("file,3"))
        hub_issuer.set_data(ca_pem)
        hub_port = hub_app.get_object_id(ObjectIdentifier("network-port,1"))
        assert hub_port.changesPending
        await hub_app.activate_changes()
        assert not hub_port.changesPending
        await asyncio.wait_for(hub_link_layer.hub_function.listening.wait(), 5)
        await wait_for(lambda: node_link_layer.connector.connected.is_set(), 10)
        (i_am,) = await hub_app.who_is(991, 991)
        node = i_am.pduSource

        # a certificate for some other key is refused, nothing changes
        other = certificate_pem(
            cari.issue(
                x509.load_pem_x509_csr(
                    certificate_signing_request(
                        generate_private_key(), csr_subject(None, "other")
                    )
                ),
                "bacnet://991",
                ca,
                ca_key,
                30,
            )
        )
        await write_file(hub_app, node, "file,1", other)
        await write_file(hub_app, node, "file,3", ca_pem)
        assert node_port.changesPending
        with pytest.raises(CertificateError) as err:
            await node_app.activate_changes()
        assert err.value.errorCode == "unknownCertificateKey"

        # the same from device A, a failed validation (Clause 16.4.1.3)
        with pytest.raises(ErrorRejectAbortNack) as nack:
            await hub_app.reinitialize_device(node, "activate-changes")
        assert "invalid-configuration-data" in str(nack.value)
        assert node_port.changesPending
        assert node_link_layer.connector.ssl_context is old_context

        # VALIDATE_CHANGES says why, and changes nothing (Clause 12.56.18)
        result = await validate(hub_app, node)
        assert result.result.errorClass == ErrorClass.security
        assert result.result.errorCode == ErrorCode.unknownCertificateKey
        assert result.property == PropertyIdentifier.operationalCertificateFile
        assert result.details == "is not for this key"
        assert node_port.command == NetworkPortCommand.idle
        assert node_port.changesPending
        assert node_link_layer.connector.ssl_context is old_context

        # a new CSR can't be made with changes pending (Clause 12.56.17)
        with pytest.raises(ErrorRejectAbortNack) as nack:
            await hub_app.write_property(
                node, "network-port,1", "command", "generate-csr-file"
            )
        assert "invalid-value-in-this-state" in str(nack.value)

        # DISCARD_CHANGES puts back the file data from when Changes_Pending
        # was last FALSE, without touching the connection or the pending key
        connection = node_link_layer.connector._conn
        await hub_app.write_property(
            node, "network-port,1", "command", "discard-changes"
        )
        assert not node_port.changesPending
        assert node_port.command == NetworkPortCommand.idle
        assert {name: f.data for name, f in node_files.items()} == original
        assert node_link_layer.connector._conn is connection
        assert node_link_layer.connector.ssl_context is old_context
        assert (copy / "node-key.pem.pending").exists()

        # 4. the operational certificate for the new key, and the new issuer
        # again, which validates
        await write_file(hub_app, node, "file,1", certificate)
        await write_file(hub_app, node, "file,3", ca_pem)
        result = await validate(hub_app, node)
        assert result.result.errorClass == ErrorClass.object
        assert result.result.errorCode == ErrorCode.success
        assert result.property is None
        assert node_port.changesPending

        # 5. ReinitializeDevice ACTIVATE_CHANGES, the Result(+) comes back
        # before the node reconnects with the new certificate
        await hub_app.reinitialize_device(node, "activate-changes")
        await wait_for(lambda: not node_port.changesPending, 5)
        await wait_for(
            lambda: node_link_layer.connector.ssl_context is not old_context, 5
        )
        assert node_link_layer.connector.ssl_context is not old_context
        assert node_key.read_bytes() != old_key
        assert not (copy / "node-key.pem.pending").exists()
        await wait_for(lambda: node_link_layer.connector.connected.is_set(), 10)

        # the hub sees the new certificate
        (connection,) = [
            c
            for c in hub_link_layer.hub_function.connections
            if c.device_uuid == bytes(node_app.device_object.deviceUUID)
        ]
        peer = connection.ws.transport.get_extra_info("ssl_object").getpeercert(
            binary_form=True
        )
        peer = x509.load_der_x509_certificate(peer)
        assert identity_uris(peer) == ["bacnet://991"]
        assert peer.issuer == ca.subject

        (i_am,) = await hub_app.who_is(991, 991)
        node = i_am.pduSource

        # the activated certificates are what DISCARD_CHANGES puts back now
        await write_file(hub_app, node, "file,1", b"not a certificate")
        assert node_port.changesPending
        await hub_app.write_property(
            node, "network-port,1", "command", "discard-changes"
        )
        assert not node_port.changesPending
        assert node_files["file,1"].data == certificate
        assert node_files["file,3"].data == ca_pem
    finally:
        await close_apps(apps)


async def test_validate_expired(monkeypatch, samples, copy):
    """An expired certificate for the key in use fails VALIDATE_CHANGES with
    CERTIFICATE_EXPIRED, nothing changes and Command is IDLE again."""
    cari = load_sample_module("cari.py")
    ca, ca_key = cari.make_ca(30)
    key = load_private_key((copy / "node-key.pem").read_bytes())
    csr = x509.load_pem_x509_csr(
        certificate_signing_request(key, csr_subject(None, "expired"))
    )
    expired = certificate_pem(cari.issue(csr, "bacnet://991", ca, ca_key, -1))

    apps = []
    try:
        # no hub, the node keeps trying to connect
        node_app = sample_app(
            monkeypatch, *load_sample("sc-node.json", samples, directory=copy)
        )
        apps.append(node_app)
        node_port = node_app.get_object_id(ObjectIdentifier("network-port,1"))
        assert node_port.commandValidationResult.result.errorCode == ErrorCode.success

        node_app.get_object_id(ObjectIdentifier("file,1")).set_data(expired)
        node_app.get_object_id(ObjectIdentifier("file,3")).set_data(certificate_pem(ca))
        await node_port.write_property("command", "validate-changes")

        result = node_port.commandValidationResult
        assert result.result.errorClass == ErrorClass.security
        assert result.result.errorCode == ErrorCode.certificateExpired
        assert node_port.command == NetworkPortCommand.idle
        assert node_port.changesPending
    finally:
        await close_apps(apps)
