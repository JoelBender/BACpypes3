"""
BACnet/SC Certificates

Key pairs, certificate signing requests and the checks of a new operational
certificate (Clause 12.56 and AB.7.4.1) for the secure-connect Network Port.
These need the 'cryptography' package, which is the 'cryptography' extra:

    pip install bacpypes3[cryptography]

The TLS contexts themselves are built by the ssl module, see tls.py.
"""

from __future__ import annotations

import datetime
import os
from typing import Any, List, Optional, Sequence, Union

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from ..debugging import ModuleLogger, bacpypes_debugging
from ..errors import ExecutionError

# some debugging
_debug = 0
_log = ModuleLogger(globals())

# the organization of a generated subject
DEFAULT_ORGANIZATION = "BACpypes3"

# a new private key from GENERATE_CSR_FILE waits in a file next to the one in
# use, with this suffix, until its operational certificate is activated
PENDING_KEY_SUFFIX = ".pending"


class CertificateError(ExecutionError):
    """An operational certificate failed a required validation of Clause
    12.56, the error class is SECURITY."""

    def __init__(self, errorCode: str, reason: str = "") -> None:
        super().__init__("security", errorCode)
        self.reason = reason

    def __str__(self) -> str:
        return f"{self.errorCode}: {self.reason}" if self.reason else self.errorCode


#
#   keys and PEM
#


def generate_private_key() -> ec.EllipticCurvePrivateKey:
    """A new P-256 key pair, the curve of the sample certificates."""
    return ec.generate_private_key(ec.SECP256R1())


def private_key_pem(key: Any) -> bytes:
    """An unencrypted PKCS #8 PEM private key, it is kept in a file readable
    only by its owner, see write_private_key()."""
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def load_private_key(data: bytes) -> Any:
    return serialization.load_pem_private_key(bytes(data), password=None)


def certificate_pem(certificate: x509.Certificate) -> bytes:
    return certificate.public_bytes(serialization.Encoding.PEM)


def public_key_bytes(key: Any) -> bytes:
    """The DER SubjectPublicKeyInfo of a public key, for comparing keys."""
    return key.public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )


def write_private_key(path: str, data: bytes) -> None:
    """Write a private key readable only by its owner, also when the file
    already exists."""
    if os.name == "nt":
        _write_windows_private_key(path, data)
        return
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as file:
        file.write(data)
    os.chmod(path, 0o600)


def _windows_security() -> tuple[Any, Any, Any, Any, Any]:
    """The pywin32 modules that restrict a private key file to its owner,
    the key is not written without them."""
    try:
        import ntsecuritycon
        import pywintypes
        import win32api
        import win32file
        import win32security
    except ImportError as err:
        raise ImportError(
            "pywin32 is needed on Windows to write a private key readable"
            " only by its owner, it is installed with the cryptography"
            ' extra: pip install "bacpypes3[cryptography]"',
            name=err.name,
        ) from err
    return ntsecuritycon, pywintypes, win32api, win32file, win32security


def _write_windows_private_key(path: str, data: bytes) -> None:
    """Create a protected sibling before publishing the key at its final path."""
    from contextlib import closing
    from uuid import uuid4

    ntsecuritycon, pywintypes, win32api, win32file, security = _windows_security()

    with closing(
        security.OpenProcessToken(win32api.GetCurrentProcess(), security.TOKEN_QUERY)
    ) as token:
        user, _ = security.GetTokenInformation(token, security.TokenUser)
    sid = security.ConvertSidToStringSid(user)
    attributes = pywintypes.SECURITY_ATTRIBUTES()
    attributes.bInheritHandle = False
    attributes.SECURITY_DESCRIPTOR = (
        security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            f"O:{sid}D:P(A;;FA;;;{sid})", security.SDDL_REVISION_1
        )
    )
    temporary = os.path.join(os.path.dirname(path), f".bacnet-key-{uuid4().hex}.tmp")
    handle = win32file.CreateFile(
        temporary,
        win32file.GENERIC_WRITE,
        0,
        attributes,
        win32file.CREATE_NEW,
        win32file.FILE_ATTRIBUTE_NORMAL,
        None,
    )
    try:
        with closing(handle):
            # Some filesystems accept security attributes without enforcing them.
            actual = security.GetSecurityInfo(
                handle,
                security.SE_FILE_OBJECT,
                security.OWNER_SECURITY_INFORMATION
                | security.DACL_SECURITY_INFORMATION,
            )
            acl = actual.GetSecurityDescriptorDacl()
            owner_ace = (
                (security.ACCESS_ALLOWED_ACE_TYPE, 0),
                ntsecuritycon.FILE_ALL_ACCESS,
                user,
            )
            if (
                actual.GetSecurityDescriptorOwner() != user
                or acl is None
                or acl.GetAceCount() != 1
                or acl.GetAce(0) != owner_ace
                or not actual.GetSecurityDescriptorControl()[0]
                & security.SE_DACL_PROTECTED
            ):
                raise PermissionError(
                    "filesystem did not apply owner-only access to the private key"
                )
            _, written = win32file.WriteFile(handle, data)
            if written != len(data):
                raise OSError("incomplete private key write")
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


def load_certificate(data: Union[bytes, str]) -> Optional[x509.Certificate]:
    """The first certificate of PEM file data, None if there is none or it
    can't be decoded."""
    if isinstance(data, str):
        data = data.encode("ascii")
    if not data or not bytes(data).strip():
        return None
    try:
        return x509.load_pem_x509_certificate(bytes(data))
    except ValueError:
        return None


def identity_uris(certificate: x509.Certificate) -> List[str]:
    """The URIs of the Subject Alternative Name, the device identity is one
    like 'bacnet://992?router' (Clause 17.3)."""
    try:
        extension = certificate.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        )
    except x509.ExtensionNotFound:
        return []
    return extension.value.get_values_for_type(x509.UniformResourceIdentifier)


#
#   certificate signing requests (Clause 12.56 Command, GENERATE_CSR_FILE)
#


def csr_subject(
    operational_certificate: Union[None, bytes, x509.Certificate],
    unique: str,
    organization: str = DEFAULT_ORGANIZATION,
) -> x509.Name:
    """The subject of a new CSR: the one of the currently active operational
    certificate, otherwise a globally unique one (Clause 12.56), here with a
    common name made from `unique`, e.g. the device instance and UUID."""
    if not isinstance(operational_certificate, x509.Certificate):
        operational_certificate = load_certificate(operational_certificate or b"")
    if (operational_certificate is not None) and len(operational_certificate.subject):
        return operational_certificate.subject
    return x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, organization),
            x509.NameAttribute(NameOID.COMMON_NAME, unique),
        ]
    )


def certificate_signing_request(key: Any, subject: x509.Name) -> bytes:
    """A PEM PKCS #10 certificate signing request signed by the key."""
    csr = x509.CertificateSigningRequestBuilder().subject_name(subject)
    return csr.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)


#
#   operational certificate validation (Clause 12.56, AB.7.4.1)
#


def directly_issued(
    certificate: x509.Certificate, issuer_certificates: Sequence[bytes]
) -> bool:
    """True if the certificate is directly signed by one of the PEM issuer
    certificates (Clause AB.7.4.1.1), ones that can't be decoded are
    skipped."""
    for data in issuer_certificates:
        issuer = load_certificate(data)
        if issuer is None:
            continue
        try:
            certificate.verify_directly_issued_by(issuer)
            return True
        except (ValueError, TypeError, InvalidSignature):
            pass
    return False


@bacpypes_debugging
def check_operational_certificate(
    operational_certificate: bytes,
    private_keys: Sequence[bytes],
    issuer_certificates: Sequence[bytes],
    now: Optional[datetime.datetime] = None,
) -> int:
    """
    The required standard validations of the Operational_Certificate_File
    (Clause 12.56), in their order, raising a CertificateError:

    - certificateMalformed, the file data is not a PEM certificate
    - unknownCertificateKey, it is not for any of the private keys
    - certificateInvalid, it is not directly signed by one of the issuers
      (Clause AB.7.4.1.1)
    - certificateExpired, now is outside its validity period

    The private keys are PEM, e.g. a new one waiting for its certificate and
    the one in use.  Returns the index of the key that matches.  Revocation
    (certificateRevoked) is optional and not checked.

    135-2024 names the key error UNKNOWN_KEY, which is error code 107 that
    was removed in revision 22; the CSML has unknown-certificate-key (204).
    """
    if _debug:
        check_operational_certificate._debug("check_operational_certificate")

    certificate = load_certificate(operational_certificate)
    if certificate is None:
        raise CertificateError("certificateMalformed", "not a PEM certificate")

    certificate_key = public_key_bytes(certificate.public_key())
    for index, data in enumerate(private_keys):
        if not data:
            continue
        try:
            key = load_private_key(data)
        except (ValueError, TypeError):
            continue
        if public_key_bytes(key.public_key()) == certificate_key:
            break
    else:
        raise CertificateError("unknownCertificateKey", "is not for this key")

    if not directly_issued(certificate, issuer_certificates):
        raise CertificateError("certificateInvalid", "is not signed by an issuer")

    if now is None:
        now = datetime.datetime.now(datetime.timezone.utc)
    if not (certificate.not_valid_before_utc <= now <= certificate.not_valid_after_utc):
        raise CertificateError("certificateExpired", "is expired or not yet valid")

    return index
