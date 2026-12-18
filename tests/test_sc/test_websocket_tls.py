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
import logging
import socket
import ssl
import sys
import threading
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
    check_own_certificate,
    create_ssl_context,
    create_ssl_context_from_pem,
    harden_ssl_context,
)

# some debugging
_debug = 0
_log = ModuleLogger(globals())

VMAC = SecureConnectAddress(xtob("AABBCCDDEEFF"))
DEVICE_UUID = uuid.UUID("12345678-1234-5678-1234-567812345678")


def node_context(pki, issuers="int.pem"):
    return create_ssl_context(pki["node.pem"], pki["node-key.pem"], pki[issuers])


def unchecked_context(pki, certificate, key, issuers, server_side=False):
    """An SSL context like create_ssl_context() builds, without checking
    the certificate against the issuers, for a peer that is configured
    differently."""
    purpose = ssl.Purpose.CLIENT_AUTH if server_side else ssl.Purpose.SERVER_AUTH
    context = ssl.create_default_context(purpose=purpose, cafile=pki[issuers])
    harden_ssl_context(context, server_side=server_side)
    context.load_cert_chain(certfile=pki[certificate], keyfile=pki[key])
    return context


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
            await connector(
                hub.uri,
                unchecked_context(pki, "node.pem", "node-key.pem", "root.pem"),
            )._connect(hub.uri)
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
#   A hub that rejects the node's certificate (#148)
#


class RejectingHub:
    """A TLS server on a thread whose only issuer is a certificate that did
    not sign the node's, like a hub configured with a different CA, so it
    rejects the node's certificate and sends the TLS alert.  (An asyncio
    server closes the connection without sending it.)

    The root would not do: OpenSSL sends the node's certificate with the
    intermediate from the node's issuers, which chains to the root.
    """

    def __init__(self, pki, attempts=1):
        self.context = unchecked_context(
            pki, "hub.pem", "hub-key.pem", "node2.pem", server_side=True
        )
        self.attempts = attempts
        self.errors = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.sock.settimeout(5)
        self.uri = f"wss://127.0.0.1:{self.sock.getsockname()[1]}/"
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def _serve(self):
        for _ in range(self.attempts):
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            try:
                with self.context.wrap_socket(conn, server_side=True) as tls:
                    tls.recv(1)
            except (OSError, ssl.SSLError) as err:
                self.errors.append(err)
            finally:
                conn.close()

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.sock.close()
        self.thread.join(5)


async def test_rejected_certificate_raises_tls_alert(pki):
    """With TLS 1.3 the hub rejects the client certificate after the node
    has sent its HTTP upgrade, the TLS alert is raised rather than
    websockets' InvalidMessage."""
    with RejectingHub(pki) as hub:
        with pytest.raises(ssl.SSLError, match="ALERT") as exc_info:
            await connector(hub.uri, node_context(pki))._connect(hub.uri)
    assert isinstance(exc_info.value.__cause__, websockets.exceptions.InvalidMessage)
    assert isinstance(hub.errors[0], ssl.SSLCertVerificationError)


async def test_rejected_certificate_in_ready(pki):
    """ready() gives up with a ConnectionError caused by the TLS alert."""
    with RejectingHub(pki) as hub:
        node = connector(hub.uri, node_context(pki), retry_count=1)
        node.start()
        try:
            with pytest.raises(ConnectionError, match="ALERT") as exc_info:
                await asyncio.wait_for(node.ready(), 5)
        finally:
            await node.close()
    assert isinstance(exc_info.value.__cause__, ssl.SSLError)


#
#   This device's own certificate (#148)
#


def test_own_certificate_not_signed_by_issuer(pki):
    """The node's certificate is signed by the intermediate, configuring only
    the root as the issuer is refused when the context is built."""
    with pytest.raises(ValueError, match="not directly signed") as exc_info:
        create_ssl_context(pki["node.pem"], pki["node-key.pem"], pki["root.pem"])
    assert "CN=node" in str(exc_info.value)
    assert "CN=root" in str(exc_info.value)


def test_own_certificate_from_pem_not_signed_by_issuer(pki):
    with open(pki["node.pem"], "rb") as certificate_file:
        certificate = certificate_file.read()
    with open(pki["root.pem"], "rb") as issuer_file:
        issuer = issuer_file.read()
    with pytest.raises(ValueError, match="not directly signed"):
        create_ssl_context_from_pem(certificate, pki["node-key.pem"], [issuer])


def test_own_certificate_hub_side(pki):
    with pytest.raises(ValueError, match="not directly signed"):
        create_ssl_context(
            pki["hub.pem"], pki["hub-key.pem"], pki["root.pem"], server_side=True
        )


def test_own_certificate_in_issuer_chain(pki):
    """The signing CA is found in a file with several certificates."""
    create_ssl_context(pki["node.pem"], pki["node-key.pem"], pki["int-root.pem"])


@pytest.mark.parametrize(
    "days, message", [(-30, "not valid until"), (60, "expired on")]
)
def test_own_certificate_validity_warns(pki, caplog, days, message):
    """Outside its validity period is a warning, the clock may be wrong."""
    with open(pki["node.pem"], "rb") as certificate_file:
        certificate = certificate_file.read()
    with open(pki["int.pem"], "rb") as issuer_file:
        issuer = issuer_file.read()
    now = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=days)
    with caplog.at_level(logging.WARNING):
        check_own_certificate(certificate, issuer, now=now)
    assert message in caplog.text


def test_own_certificate_valid_is_quiet(pki, caplog):
    with caplog.at_level(logging.WARNING):
        node_context(pki)
    assert caplog.text == ""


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
