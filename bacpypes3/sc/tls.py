#!/usr/bin/python

"""
BACnet Secure Connect - Transport Layer Security

BACnet/SC only permits TLS-secured ("wss") WebSocket connections and requires
mutual TLS authentication using operational credentials (see Annex AB /
Clause AB.7.4).  This module builds the SSL contexts used by the hub connector
and, later, the hub function.

For initial bring-up the operational credentials are supplied as PEM file paths
(operational certificate, private key, and the accepted issuer/CA
certificates).  Modelling the credentials as BACnet File objects
(Operational_Certificate_File, Issuer_Certificate_Files,
Certificate_Signing_Request_File) is deferred.

Clause AB.7.4 asks for exactly four checks of the peer's operational
certificate: well formed, within its validity window, not revoked (if that is
known), and directly signed by one of the configured issuer certificates.
OpenSSL does the verification, with these adjustments:

- every configured issuer is a trust anchor (VERIFY_X509_PARTIAL_CHAIN), so a
  signing CA that is an intermediate works without its root,
- strict RFC 5280 profile checks (VERIFY_X509_STRICT) are off,
- no hostname or subject matching,
- "directly signed" is checked after the handshake by check_directly_signed(),
  which needs Python 3.13 or later and is skipped on earlier versions.

Known limitation: OpenSSL also checks the extended key usage, which is an
additional check that Python's ssl module cannot turn off.  A hub's
certificate must allow serverAuth and a node's certificate clientAuth, so
operational certificates should carry both, or no extended key usage at all.

This device's own operational certificate is checked against the configured
issuers when a context is built, see check_own_certificate().
"""

from __future__ import annotations

import datetime
import os
import re
import ssl
import tempfile
from typing import Any, Optional, Sequence
from urllib.parse import urlparse

from ..debugging import ModuleLogger, bacpypes_debugging

# some debugging
_debug = 0
_log = ModuleLogger(globals())

# the only permitted URI scheme for BACnet/SC connections
WSS_SCHEME = "wss"

# OpenSSL's X509_V_FLAG_PARTIAL_CHAIN, the ssl module has a name for it as of
# Python 3.10
VERIFY_X509_PARTIAL_CHAIN = getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0x80000)

# one certificate in PEM data that may hold several
PEM_CERTIFICATE_RE = re.compile(
    rb"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", re.DOTALL
)


@bacpypes_debugging
def require_wss(uri: str) -> None:
    """Raise a ValueError if the URI does not use the secure 'wss' scheme.

    BACnet/SC only permits TLS-secured WebSocket connections; a malformed URI
    or any scheme other than 'wss' is not supported (Clauses AB.5.4, AB.7.2).
    """
    if _debug:
        require_wss._debug("require_wss %r", uri)

    scheme = urlparse(uri).scheme
    if scheme != WSS_SCHEME:
        raise ValueError(
            f"BACnet/SC requires the {WSS_SCHEME!r} scheme, got {scheme!r}: {uri!r}"
        )


@bacpypes_debugging
def harden_ssl_context(
    context: ssl.SSLContext, *, server_side: bool = False
) -> ssl.SSLContext:
    """Apply the BACnet/SC TLS policy to an SSL context (Clause AB.7.4).

    TLS 1.3 is required and mutual authentication is enforced.  Per the
    standard no hostname/subject checks are performed by default, only that the
    peer's operational certificate is valid and signed by a configured CA.
    """
    if _debug:
        harden_ssl_context._debug(
            "harden_ssl_context %r server_side=%r", context, server_side
        )

    # TLS 1.3 is required
    context.minimum_version = ssl.TLSVersion.TLSv1_3

    # mutual authentication, but no hostname/subject matching by default
    context.check_hostname = False
    context.verify_mode = ssl.CERT_REQUIRED

    # Clause AB.7.4 requires exactly four checks (well-formed, in validity
    # period, not revoked if known, signed by a configured CA) and states that
    # "no additional checks beyond the above shall be performed by default".
    # Newer OpenSSL/Python enable strict X.509 verification in the default
    # context (which, for example, rejects certificates lacking an Authority
    # Key Identifier); that harms interoperability, so it is disabled here.
    if hasattr(ssl, "VERIFY_X509_STRICT"):
        context.verify_flags &= ~ssl.VERIFY_X509_STRICT

    # the issuer certificate store holds the signing CAs that directly sign
    # operational certificates (Clause AB.7.4.1), which need not be
    # self-signed roots; without this flag Python before 3.13 rejects a peer
    # signed by a configured intermediate CA
    context.verify_flags |= VERIFY_X509_PARTIAL_CHAIN

    return context


@bacpypes_debugging
def check_directly_signed(ssl_object: Any, context: ssl.SSLContext) -> None:
    """Raise an SSLCertVerificationError if the peer's operational certificate
    is not directly signed by one of the issuer certificates configured in the
    context (Clause AB.7.4 (d)).

    OpenSSL accepts a certificate that reaches a configured issuer through
    intermediate certificates the peer supplies.  The verified chain starts
    with the peer's certificate, and the certificate after it is the one that
    signed it, which must be a configured issuer.  A chain of one is a peer
    certificate that is itself configured as an issuer.

    The verified chain is only available as of Python 3.13; on earlier
    versions the check is skipped.
    """
    if _debug:
        check_directly_signed._debug("check_directly_signed %r", ssl_object)

    get_verified_chain = getattr(ssl_object, "get_verified_chain", None)
    if get_verified_chain is None:
        if _debug:
            check_directly_signed._debug("    - verified chain not available")
        return

    # DER-encoded certificates, the peer's first
    chain = [bytes(certificate) for certificate in get_verified_chain()]
    if _debug:
        check_directly_signed._debug("    - verified chain length: %r", len(chain))
    if len(chain) < 2:
        return

    issuers = set(context.get_ca_certs(binary_form=True))
    if chain[1] not in issuers:
        raise ssl.SSLCertVerificationError(
            "peer certificate is not directly signed by a configured issuer"
        )


@bacpypes_debugging
def check_own_certificate(
    operational_certificate: bytes,
    issuer_certificates: bytes,
    *,
    now: Optional[datetime.datetime] = None,
) -> None:
    """Check this device's operational certificate (PEM) against the issuer
    certificates (PEM, one or more) before it is used.

    The peer checks the certificate during the TLS handshake (Clause AB.7.4).
    With TLS 1.3 a node only learns about a rejection from a TLS alert after
    it has sent its HTTP upgrade request, so a configuration mistake shows up
    as a hub that won't accept the connection.  Checking first gives a clear
    error at start-up:

    - not directly signed by one of the issuer certificates raises a
      ValueError, the issuers are the ones the peers are expected to trust
      (Clauses 12.56, AB.7.4.1.1),
    - outside its validity period is a warning, this device's clock may be
      wrong (e.g. no real-time clock), and the peer checks it with its own.

    The checks need the cryptography package, without it they are skipped
    with a warning.
    """
    if _debug:
        check_own_certificate._debug("check_own_certificate")

    try:
        from . import certificate as sc_certificate
    except ImportError:
        check_own_certificate._warning(
            "the cryptography package is not installed, the operational"
            " certificate is not checked against the issuer certificates"
        )
        return

    certificate = sc_certificate.load_certificate(operational_certificate)
    if certificate is None:
        # the ssl module has already accepted it
        if _debug:
            check_own_certificate._debug("    - not decoded")
        return

    issuers = PEM_CERTIFICATE_RE.findall(bytes(issuer_certificates))
    if not sc_certificate.directly_issued(certificate, issuers):
        issuer_names = []
        for data in issuers:
            issuer = sc_certificate.load_certificate(data)
            if issuer is not None:
                issuer_names.append(issuer.subject.rfc4514_string())
        raise ValueError(
            f"the operational certificate {certificate.subject.rfc4514_string()!r}"
            f" is issued by {certificate.issuer.rfc4514_string()!r}, it is not"
            " directly signed by one of the issuer certificates"
            f" ({', '.join(repr(name) for name in issuer_names) or 'none'})"
        )

    if now is None:
        now = datetime.datetime.now(datetime.timezone.utc)
    if now < certificate.not_valid_before_utc:
        check_own_certificate._warning(
            "the operational certificate is not valid until %s, check the clock",
            certificate.not_valid_before_utc.isoformat(),
        )
    elif now > certificate.not_valid_after_utc:
        check_own_certificate._warning(
            "the operational certificate expired on %s",
            certificate.not_valid_after_utc.isoformat(),
        )


@bacpypes_debugging
def create_ssl_context(
    operational_certificate: str,
    private_key: str,
    issuer_certificates: str,
    *,
    server_side: bool = False,
) -> ssl.SSLContext:
    """Build an SSL context for a BACnet/SC connection from PEM files.

    :param operational_certificate: path to this node's operational certificate
    :param private_key: path to the matching private key
    :param issuer_certificates: path to the accepted issuer/CA certificate(s)
    :param server_side: build a context for accepting connections (hub side)
    """
    if _debug:
        create_ssl_context._debug(
            "create_ssl_context %r %r %r server_side=%r",
            operational_certificate,
            private_key,
            issuer_certificates,
            server_side,
        )

    purpose = ssl.Purpose.CLIENT_AUTH if server_side else ssl.Purpose.SERVER_AUTH
    context = ssl.create_default_context(purpose=purpose, cafile=issuer_certificates)

    harden_ssl_context(context, server_side=server_side)

    # this node's operational certificate and matching private key
    context.load_cert_chain(certfile=operational_certificate, keyfile=private_key)

    # signed by one of the issuers, so the peers accept it
    with open(operational_certificate, "rb") as certificate_file:
        certificate_data = certificate_file.read()
    with open(issuer_certificates, "rb") as issuers_file:
        issuers_data = issuers_file.read()
    check_own_certificate(certificate_data, issuers_data)

    return context


@bacpypes_debugging
def create_ssl_context_from_pem(
    operational_certificate: bytes,
    private_key: str,
    issuer_certificates: Sequence[bytes],
    *,
    server_side: bool = False,
) -> ssl.SSLContext:
    """Build an SSL context for a BACnet/SC connection from the contents of
    the File objects referenced by a Network Port (Clause 12.56): the PEM
    operational certificate and the PEM issuer certificates, empty ones are
    skipped.  The private key is not a BACnet object, it stays a PEM file.

    :param operational_certificate: this node's operational certificate (PEM)
    :param private_key: path to the matching private key
    :param issuer_certificates: the accepted issuer certificates (PEM)
    :param server_side: build a context for accepting connections (hub side)
    """
    if _debug:
        create_ssl_context_from_pem._debug(
            "create_ssl_context_from_pem %r server_side=%r", private_key, server_side
        )

    if not operational_certificate:
        raise ValueError("no operational certificate")
    issuers = "\n".join(
        bytes(issuer).decode("ascii") for issuer in issuer_certificates if issuer
    )
    if not issuers:
        raise ValueError("no issuer certificates")

    # only the configured issuers, not the system certificate store
    purpose = ssl.Purpose.CLIENT_AUTH if server_side else ssl.Purpose.SERVER_AUTH
    context = ssl.create_default_context(purpose=purpose, cadata=issuers)

    harden_ssl_context(context, server_side=server_side)

    # the ssl module only loads a certificate chain from a file
    fd, path = tempfile.mkstemp(suffix=".pem")
    try:
        with os.fdopen(fd, "wb") as certificate_file:
            certificate_file.write(bytes(operational_certificate))
        context.load_cert_chain(certfile=path, keyfile=private_key)
    finally:
        os.unlink(path)

    # signed by one of the issuers, so the peers accept it
    check_own_certificate(bytes(operational_certificate), issuers.encode("ascii"))

    return context
