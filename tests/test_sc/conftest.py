"""
Shared fixtures for the BACnet/SC tests.
"""

import datetime

import pytest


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
    make("node2", intermediate, int_key)

    # the hub also sending its signing CA, for an indirect chain to the root
    (path / "hub-chain.pem").write_bytes(hub_pem + int_pem)
    (path / "int-root.pem").write_bytes(int_pem + root_pem)

    return {entry.name: str(entry) for entry in path.iterdir()}
