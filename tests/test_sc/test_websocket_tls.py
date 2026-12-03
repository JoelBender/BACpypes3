#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Test BACnet/SC WebSockets and TLS
---------------------------------

The hub connector's secure WebSocket connection (Clause AB.7) against a real
local "wss" server, using a throwaway PKI: a root CA, an intermediate signing
CA, and operational certificates for a hub and a node signed by the
intermediate.
"""

import asyncio
import datetime
import ssl
import sys
import uuid

import pytest
import websockets
from websockets.asyncio.server import serve

from bacpypes3.debugging import ModuleLogger, xtob
from bacpypes3.pdu import SecureConnectAddress
from bacpypes3.sc import service
from bacpypes3.sc.service import HUB_SUBPROTOCOL, SCHubConnector
from bacpypes3.sc.tls import (
    VERIFY_X509_PARTIAL_CHAIN,
    check_directly_signed,
    create_ssl_context,
    harden_ssl_context,
)

# some debugging
_debug = 0
_log = ModuleLogger(globals())

VMAC = SecureConnectAddress(xtob("AABBCCDDEEFF"))
DEVICE_UUID = uuid.UUID("12345678-1234-5678-1234-567812345678")


#
#   Throwaway PKI
#


@pytest.fixture(scope="module")
def pki(tmp_path_factory):
    """Write a root CA, an intermediate signing CA, and hub and node
    operational certificates (P-256 ECDSA) as PEM files, return the paths."""
    x509 = pytest.importorskip("cryptography.x509")
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    path = tmp_path_factory.mktemp("sc-pki")
    now = datetime.datetime.now(datetime.timezone.utc)

    def make(name, issuer=None, issuer_key=None, ca=False):
        key = ec.generate_private_key(ec.SECP256R1())
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        builder = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer.subject if issuer else subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=30))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), True)
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False
            )
        )
        if issuer:
            builder = builder.add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(
                    issuer_key.public_key()
                ),
                False,
            )
        if ca:
            builder = builder.add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=True,
                    crl_sign=True,
                    encipher_only=False,
                    decipher_only=False,
                ),
                True,
            )
        else:
            builder = builder.add_extension(
                x509.ExtendedKeyUsage(
                    [ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]
                ),
                False,
            )
        cert = builder.sign(issuer_key or key, hashes.SHA256())

        pem = cert.public_bytes(serialization.Encoding.PEM)
        (path / f"{name}.pem").write_bytes(pem)
        (path / f"{name}-key.pem").write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        return cert, key, pem

    root, root_key, root_pem = make("root", ca=True)
    intermediate, int_key, int_pem = make("int", root, root_key, ca=True)
    _, _, hub_pem = make("hub", intermediate, int_key)
    make("node", intermediate, int_key)

    # the hub also sending its signing CA, for an indirect chain to the root
    (path / "hub-chain.pem").write_bytes(hub_pem + int_pem)
    (path / "int-root.pem").write_bytes(int_pem + root_pem)

    return {entry.name: str(entry) for entry in path.iterdir()}


def node_context(pki, issuers="int.pem"):
    return create_ssl_context(pki["node.pem"], pki["node-key.pem"], pki[issuers])


def hub_context(pki, certificate="hub.pem"):
    return create_ssl_context(
        pki[certificate], pki["hub-key.pem"], pki["int.pem"], server_side=True
    )


async def echo_hub(ws):
    """Hold the connection open until the client closes it."""
    await ws.wait_closed()


class Hub:
    """A local wss server, the URI to connect to it, and the connections it
    accepted."""

    def __init__(self, ssl_context, handler=echo_hub, subprotocol=HUB_SUBPROTOCOL):
        self.ssl_context = ssl_context
        self.handler = handler
        self.subprotocol = subprotocol
        self.connections = []

    async def _handler(self, ws):
        self.connections.append(ws)
        await self.handler(ws)

    def _select_subprotocol(self, connection, subprotocols):
        return self.subprotocol

    async def __aenter__(self):
        self.server = await serve(
            self._handler,
            "127.0.0.1",
            0,
            ssl=self.ssl_context,
            select_subprotocol=self._select_subprotocol,
        )
        port = self.server.sockets[0].getsockname()[1]
        self.uri = f"wss://127.0.0.1:{port}/"
        return self

    async def __aexit__(self, *exc):
        self.server.close()
        await self.server.wait_closed()


def connector(uri, ssl_context, **kwargs):
    return SCHubConnector(VMAC, DEVICE_UUID, uri, ssl_context=ssl_context, **kwargs)


#
#   Issuer certificates (Clause AB.7.4)
#


async def test_intermediate_issuer_only(pki):
    """A signing CA that is an intermediate can be the only configured
    issuer, on every Python version."""
    async with Hub(hub_context(pki)) as hub:
        conn = await connector(hub.uri, node_context(pki))._connect(hub.uri)
        try:
            assert conn.subprotocol == HUB_SUBPROTOCOL
        finally:
            await conn.close()


async def test_issuer_with_root(pki):
    """Configuring the root as well as the signing CA still connects."""
    async with Hub(hub_context(pki, "hub-chain.pem")) as hub:
        conn = await connector(hub.uri, node_context(pki, "int-root.pem"))._connect(
            hub.uri
        )
        await conn.close()


@pytest.mark.skipif(
    sys.version_info < (3, 13), reason="the verified chain needs Python 3.13"
)
async def test_indirect_signature_rejected(pki):
    """A hub certificate that only reaches the configured root through an
    intermediate it sends is not directly signed (Clause AB.7.4 (d))."""
    async with Hub(hub_context(pki, "hub-chain.pem")) as hub:
        with pytest.raises(ssl.SSLCertVerificationError, match="directly signed"):
            await connector(hub.uri, node_context(pki, "root.pem"))._connect(hub.uri)
        await asyncio.sleep(0.05)
        assert hub.connections[0].close_code == 1008


#
#   WebSocket connection (Clauses AB.7.1 to AB.7.3)
#


async def test_missing_subprotocol_rejected(pki):
    async with Hub(hub_context(pki), subprotocol=None) as hub:
        with pytest.raises(websockets.exceptions.NegotiationError):
            await connector(hub.uri, node_context(pki))._connect(hub.uri)
        await asyncio.sleep(0.05)
        assert hub.connections[0].close_code == 1002


async def test_ssl_context_required():
    with pytest.raises(ValueError, match="SSL context"):
        await connector("wss://hub.example.org/", None)._connect(
            "wss://hub.example.org/"
        )


async def test_connect_options(monkeypatch):
    """No Ping/Pong keep-alive, no compression, and a message size limit
    above the maximum BVLC length."""
    calls = []

    class Conn:
        subprotocol = HUB_SUBPROTOCOL

        class transport:
            @staticmethod
            def get_extra_info(name):
                return None

    async def connect(uri, **kwargs):
        calls.append(kwargs)
        return Conn()

    monkeypatch.setattr(service.websockets, "connect", connect)
    context = ssl.create_default_context()
    await connector("wss://hub/", context, maximum_bvlc_length=1497)._connect(
        "wss://hub/"
    )
    await connector("wss://hub/", context, maximum_bvlc_length=0xFFFF)._connect(
        "wss://hub/"
    )

    assert calls[0]["ssl"] is context
    assert calls[0]["ping_interval"] is None
    assert calls[0]["compression"] is None
    assert calls[0]["max_size"] == service.WEBSOCKET_MAX_MESSAGE_SIZE
    assert calls[0]["subprotocols"] == [HUB_SUBPROTOCOL]
    assert calls[1]["max_size"] >= 0xFFFF


async def test_text_frame_closes_with_1003(pki):
    """A text frame closes the connection with 1003 (Clause AB.7.5.3)."""

    async def handler(ws):
        await ws.recv()  # the Connect-Request
        await ws.send("not a BVLC message")
        await ws.wait_closed()

    async with Hub(hub_context(pki), handler=handler) as hub:
        node = connector(
            hub.uri,
            node_context(pki),
            minimum_reconnect_time=60,
            maximum_reconnect_time=60,
        )
        node.start()
        try:
            for _ in range(100):
                if hub.connections and hub.connections[0].close_code:
                    break
                await asyncio.sleep(0.02)
            assert hub.connections[0].close_code == 1003
        finally:
            await node.close()


#
#   check_directly_signed() on its own
#


class SSLObject:
    def __init__(self, chain):
        self.chain = chain

    def get_verified_chain(self):
        return self.chain


class Context:
    def __init__(self, issuers):
        self.issuers = issuers

    def get_ca_certs(self, binary_form=False):
        return self.issuers


def test_directly_signed():
    check_directly_signed(SSLObject([b"peer", b"int"]), Context([b"int", b"root"]))


def test_not_directly_signed():
    with pytest.raises(ssl.SSLCertVerificationError):
        check_directly_signed(SSLObject([b"peer", b"int", b"root"]), Context([b"root"]))


def test_peer_configured_as_issuer():
    check_directly_signed(SSLObject([b"peer"]), Context([b"peer"]))


def test_verified_chain_not_available():
    # Python before 3.13, the check is skipped
    check_directly_signed(object(), Context([]))


def test_partial_chain_flag():
    context = ssl.create_default_context()
    context.verify_flags &= ~VERIFY_X509_PARTIAL_CHAIN
    harden_ssl_context(context)
    assert context.verify_flags & VERIFY_X509_PARTIAL_CHAIN
