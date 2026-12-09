#!/usr/bin/env python3

"""
Generate the test PKI for the BACnet/SC samples
===============================================

Creates a signing CA and an operational certificate for each sample device,
directly signed by the CA (Clause AB.7.4.1), and copies the certificates into
the File objects of the device's JSON file:

    ca.pem                          the signing CA, the issuer certificate of all
    hub.pem, hub-key.pem            sc-hub.json, the hub device
    failover-hub.pem, failover-hub-key.pem
                                    sc-failover-hub.json, the failover hub device
    node.pem, node-key.pem          sc-node.json, the node device
    router-1.pem, router-1-key.pem  sc-router-1.json, the first router
    router-2.pem, router-2-key.pem  sc-router-2.json, the second router
    direct-a.pem, direct-a-key.pem  sc-direct-a.json, accepts direct connections
    direct-b.pem, direct-b-key.pem  sc-direct-b.json, initiates direct connections

Each operational certificate has the device identity of Clause 17.3 as a
Subject Alternative Name URI, made from the JSON file: 'bacnet://<instance>',
with '?router' for a device with more than one network port and '?hub' for a
port with the hub function enabled, e.g. 'bacnet://992?router'.  This is the
same as cari.py.

These are for testing only, the private keys are not protected.  The CA's
private key is not kept, running this again replaces every certificate.

The certificates use P-256 ECDSA keys and SHA-256 signatures, the BACnet/SC
TLS profile (Clause AB.7.4.2), and allow both serverAuth and clientAuth,
because a device's certificate is used for initiating and for accepting
connections and OpenSSL checks the extended key usage.

Needs the 'cryptography' package:

    python make-certs.py [--days 3650]
"""

import argparse
import datetime
import json
import os

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

HERE = os.path.dirname(os.path.abspath(__file__))

# the JSON file of each device and the name of its certificate files
DEVICES = (
    ("sc-hub.json", "hub"),
    ("sc-failover-hub.json", "failover-hub"),
    ("sc-node.json", "node"),
    ("sc-router-1.json", "router-1"),
    ("sc-router-2.json", "router-2"),
    ("sc-direct-a.json", "direct-a"),
    ("sc-direct-b.json", "direct-b"),
)


def device_identity(filename: str) -> str:
    """The device identity URI of a sample device (Clause 17.3), with the
    permission to relay identities: 'router' if the device has more than one
    network port, 'hub' if its secure-connect port hosts a hub function."""
    with open(os.path.join(HERE, filename)) as file:
        objects = json.load(file)["application"]

    (device,) = [o for o in objects if o["object-identifier"].startswith("device,")]
    instance = int(device["object-identifier"].split(",")[1])
    ports = [o for o in objects if o["object-identifier"].startswith("network-port,")]
    router = len(ports) > 1
    hub = any(
        o.get("network-type") == "secure-connect" and o.get("sc-hub-function-enable")
        for o in ports
    )

    parameters = [name for name, flag in (("router", router), ("hub", hub)) if flag]
    if parameters:
        return f"bacnet://{instance}?" + "&".join(parameters)
    return f"bacnet://{instance}"


def name(common_name: str) -> x509.Name:
    return x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "BACpypes3 samples"),
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
        ]
    )


def make_ca(days: int):
    key = ec.generate_private_key(ec.SECP256R1())
    subject = name("BACnet/SC sample signing CA (test only)")
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    return certificate, key


def make_operational(common_name: str, uri: str, ca_certificate, ca_key, days: int):
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name(common_name))
        .issuer_name(ca_certificate.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=True,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage(
                [ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]
            ),
            critical=False,
        )
        .add_extension(
            x509.SubjectAlternativeName([x509.UniformResourceIdentifier(uri)]),
            critical=False,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    return certificate, key


def certificate_pem(certificate) -> bytes:
    return certificate.public_bytes(serialization.Encoding.PEM)


def key_pem(key) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def write(filename: str, data: bytes) -> None:
    path = os.path.join(HERE, filename)
    with open(path, "wb") as file:
        file.write(data)
    print("wrote", filename)


def update_json(filename: str, certificate: bytes, issuer: bytes) -> None:
    """Copy the certificates into the File objects that the secure-connect
    network port refers to: the operational certificate, the first issuer
    certificate (the second is empty), and an empty certificate signing
    request."""
    path = os.path.join(HERE, filename)
    with open(path) as file:
        config = json.load(file)

    objects = {obj["object-identifier"]: obj for obj in config["application"]}
    ports = [
        obj
        for obj in config["application"]
        if obj.get("network-type") == "secure-connect"
    ]
    if len(ports) != 1:
        raise RuntimeError(f"{filename}: one secure-connect network port expected")
    port = ports[0]

    def file_object(objid: str) -> dict:
        obj = objects.get(objid)
        if (obj is None) or (not objid.startswith("file,")):
            raise RuntimeError(f"{filename}: no file object {objid}")
        return obj

    def lines(pem: bytes) -> list:
        return pem.decode("ascii").splitlines()

    file_object(port["operational-certificate-file"])["file-data"] = lines(certificate)
    issuer_files = port["issuer-certificate-files"]
    file_object(issuer_files[0])["file-data"] = lines(issuer)
    for objid in issuer_files[1:]:
        file_object(objid)["file-data"] = []
    file_object(port["certificate-signing-request-file"])["file-data"] = []

    with open(path, "w") as file:
        json.dump(config, file, indent=4)
        file.write("\n")
    print("updated", filename)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    parser.add_argument(
        "--days", type=int, default=3650, help="validity period (default 3650)"
    )
    args = parser.parse_args()

    ca_certificate, ca_key = make_ca(args.days)
    ca = certificate_pem(ca_certificate)
    write("ca.pem", ca)

    for json_filename, device in DEVICES:
        certificate, key = make_operational(
            f"BACnet/SC sample {device} (test only)",
            device_identity(json_filename),
            ca_certificate,
            ca_key,
            args.days,
        )
        write(f"{device}.pem", certificate_pem(certificate))
        write(f"{device}-key.pem", key_pem(key))
        update_json(json_filename, certificate_pem(certificate), ca)


if __name__ == "__main__":
    main()
