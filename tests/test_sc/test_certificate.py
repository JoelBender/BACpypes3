#!/usr/bin/env python

"""
Test the BACnet/SC certificate and CARI library modules
-------------------------------------------------------

bacpypes3.sc.cari reads and writes the CARI file format (Annex AA.2), and
bacpypes3.sc.certificate makes key pairs and CSRs and checks a new
operational certificate (Clause 12.56): malformed, for an unknown key, not
signed by an issuer, expired, in that order.
"""

import datetime
import os
import sys

import pytest

x509 = pytest.importorskip("cryptography.x509")

from cryptography.hazmat.primitives import hashes
from cryptography.x509.oid import NameOID

from bacpypes3.sc.cari import ROOT, CARIError, CARIFile, bacnet_uri
from bacpypes3.sc.certificate import (
    CertificateError,
    certificate_pem,
    certificate_signing_request,
    check_operational_certificate,
    csr_subject,
    generate_private_key,
    private_key_pem,
    write_private_key,
)

NOW = datetime.datetime.now(datetime.timezone.utc)


def name(common_name):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def make_ca(common_name="test CA"):
    key = generate_private_key()
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name(common_name))
        .issuer_name(name(common_name))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(NOW - datetime.timedelta(days=1))
        .not_valid_after(NOW + datetime.timedelta(days=10))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(key, hashes.SHA256())
    )
    return certificate, key


def issue(csr_pem, ca, ca_key, days=10):
    csr = x509.load_pem_x509_csr(csr_pem)
    return certificate_pem(
        x509.CertificateBuilder()
        .subject_name(csr.subject)
        .issuer_name(ca.subject)
        .public_key(csr.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(NOW - datetime.timedelta(days=1))
        .not_valid_after(NOW + datetime.timedelta(days=days))
        .sign(ca_key, hashes.SHA256())
    )


@pytest.fixture
def pki():
    ca, ca_key = make_ca()
    key = generate_private_key()
    csr = certificate_signing_request(key, csr_subject(None, "device 1"))
    return {
        "ca": certificate_pem(ca),
        "ca_key": ca_key,
        "key": private_key_pem(key),
        "csr": csr,
        "certificate": issue(csr, ca, ca_key),
        "ca_object": ca,
    }


def test_csr_subject(pki):
    csr = x509.load_pem_x509_csr(pki["csr"])
    assert csr.is_signature_valid
    assert csr.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value == (
        "device 1"
    )

    # the subject of the active operational certificate is kept
    subject = csr_subject(pki["certificate"], "something else")
    assert subject == csr.subject

    # an empty or malformed certificate gets a new subject
    assert csr_subject(b"", "u").get_attributes_for_oid(NameOID.COMMON_NAME)
    assert csr_subject(b"junk", "u") == csr_subject(None, "u")


def test_check_valid(pki):
    other = private_key_pem(generate_private_key())
    assert (
        check_operational_certificate(pki["certificate"], [pki["key"]], [pki["ca"]])
        == 0
    )

    # the pending key first, then the one in use; empty issuers are skipped
    assert (
        check_operational_certificate(
            pki["certificate"], [other, pki["key"]], [b"", pki["ca"]]
        )
        == 1
    )


@pytest.mark.parametrize(
    "change, error_code",
    [
        (lambda p: {"certificate": b"not a certificate"}, "certificateMalformed"),
        (
            lambda p: {"key": private_key_pem(generate_private_key())},
            "unknownCertificateKey",
        ),
        (
            lambda p: {"ca": certificate_pem(make_ca("another CA")[0])},
            "certificateInvalid",
        ),
        (
            lambda p: {
                "certificate": issue(p["csr"], p["ca_object"], p["ca_key"], days=-1)
            },
            "certificateExpired",
        ),
    ],
)
def test_check_errors(pki, change, error_code):
    pki.update(change(pki))
    with pytest.raises(CertificateError) as err:
        check_operational_certificate(pki["certificate"], [pki["key"]], [pki["ca"]])
    assert err.value.errorClass == "security"
    assert err.value.errorCode == error_code


@pytest.mark.parametrize("existing", [False, True])
def test_write_private_key(tmp_path, existing):
    path = str(tmp_path / "key.pem")
    if existing:
        with open(path, "wb") as file:
            file.write(b"old")
        os.chmod(path, 0o644)
    write_private_key(path, b"new")
    assert (tmp_path / "key.pem").read_bytes() == b"new"
    if os.name != "nt":
        assert os.stat(path).st_mode & 0o777 == 0o600
        return

    from contextlib import closing

    import ntsecuritycon
    import win32api
    import win32security as security

    with closing(
        security.OpenProcessToken(win32api.GetCurrentProcess(), security.TOKEN_QUERY)
    ) as token:
        user, _ = security.GetTokenInformation(token, security.TokenUser)
    info = security.GetFileSecurity(
        path, security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION
    )
    assert info.GetSecurityDescriptorOwner() == user
    assert info.GetSecurityDescriptorControl()[0] & security.SE_DACL_PROTECTED
    acl = info.GetSecurityDescriptorDacl()
    assert acl.GetAceCount() == 1
    assert acl.GetAce(0) == (
        (security.ACCESS_ALLOWED_ACE_TYPE, 0),
        ntsecuritycon.FILE_ALL_ACCESS,
        user,
    )


def test_write_private_key_without_pywin32(tmp_path, monkeypatch):
    # without pywin32 the key is not written unprotected, the error says
    # what is missing and how to install it
    for name in (
        "ntsecuritycon",
        "pywintypes",
        "win32api",
        "win32file",
        "win32security",
    ):
        monkeypatch.setitem(sys.modules, name, None)
    path = tmp_path / "key.pem"
    with monkeypatch.context() as patch:
        patch.setattr(os, "name", "nt")
        with pytest.raises(
            ImportError, match=r"pywin32 .*bacpypes3\[cryptography\]"
        ) as err:
            write_private_key(str(path), b"new")
    assert err.value.name == "ntsecuritycon"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="Windows file sharing")
def test_locked_private_key_survives_failed_replacement(tmp_path):
    path = tmp_path / "key.pem"
    write_private_key(str(path), b"old")
    with path.open("rb") as reader:
        with pytest.raises(PermissionError):
            write_private_key(str(path), b"new")
        assert reader.read() == b"old"
    assert list(tmp_path.iterdir()) == [path]


def test_cari_request_round_trip(pki):
    cari = CARIFile()
    port = cari.add_request(
        992, "1", "router-1", pki["csr"], router=True, private_key=pki["key"]
    )
    assert port.identity == "bacnet://992?router"
    cari.add_request(990, "1", "hub", pki["csr"], hub=True)
    cari.set_notes("request-notes.txt", "two ports")

    cari = CARIFile.from_bytes(cari.to_bytes())
    assert [(p.instance, p.port_id, p.identity) for p in cari.ports()] == [
        (990, "1", "bacnet://990?hub"),
        (992, "1", "bacnet://992?router"),
    ]
    port = cari.port(992, "1")
    assert cari.port_files(port, "csr") == {"router-1": pki["csr"]}
    assert cari.port_files(port, "key") == {"router-1": pki["key"]}
    assert cari.notes == {"request-notes.txt": "two ports"}

    with pytest.raises(ValueError):
        cari.add_request(992, "1", "again", pki["csr"])
    with pytest.raises(ValueError):
        cari.add_request(1, "a/b", "x", pki["csr"])


def test_cari_response_parts(pki):
    cari = CARIFile()
    cari.add_request(7, "2", "x", pki["csr"])
    cari.add_file(f"{ROOT}issuer/iss-1.pem", pki["ca"])
    cari.add_file(f"{ROOT}errors.txt", b"device-7\tport-2\tno\n")
    assert cari.issuers == [pki["ca"]]
    assert cari.errors == [["device-7", "port-2", "no"]]

    cari.add_file(f"{ROOT}issuer/iss-3.pem", pki["ca"])
    with pytest.raises(CARIError):
        cari.ports()


def test_bacnet_uri():
    assert bacnet_uri(1) == "bacnet://1"
    assert bacnet_uri(1, router=True, hub=True) == "bacnet://1?router&hub"
