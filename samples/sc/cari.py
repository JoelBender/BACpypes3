#!/usr/bin/env python3

"""
BACnet/SC Certificate Authority Requirements Interchange Files
==============================================================

Gets certificates for the sample devices from a site certificate authority
with the Certificate Authority Requirements Interchange (CARI) file format of
Annex AA.2, a zip file of a 'cert1/' folder that is exchanged out-of-band.

    python cari.py request [--json sc-node.json ...] [-o cari-request.zip]
    python cari.py sign cari-request.zip [--new-ca] [-o cari-response.zip]
    python cari.py install cari-response.zip [--json sc-node.json ...]

- request: for the secure-connect network port of each device, generate a new
  private key and a PKCS#10 certificate signing request.  The CSR goes into
  the port's Certificate_Signing_Request_File object in the JSON file and into
  the request file, as 'cert1/device-<instance>/port-<id>/csr-<name>.pem'.  A
  device with more than one network port is a router, and gets an empty
  'router/' folder, and a port with the hub function enabled gets an empty
  'hub/' folder.  The new private key is kept next to the current one, with a
  '.pending' suffix, until the certificate is installed, so the device keeps
  working in the meantime.  With --include-keys the key is also put in the
  request file as 'key-<name>.pem', which the CA ignores and returns.
- sign: a test CA.  Signs each CSR with the sample CA, ca.pem and ca-key.pem,
  or with a new one with --new-ca, and writes the response file: each
  request file and folder, an 'opr-<name>.pem' operational certificate next
  to each CSR, the CA certificate as 'issuer/iss-1.pem', 'errors.txt' with a
  line for each CSR that wasn't signed, and 'response-notes.txt'.  The
  certificate has the device identity Subject Alternative Name of Clause 17,
  e.g. 'bacnet://992?router' or 'bacnet://990?hub', from the request's
  folders.  A real site CA does this part.
- install: checks that each operational certificate in the response file
  matches the new private key and is signed by one of the issuer
  certificates, then copies the certificates into the device's File objects
  (Clause AB.7.4.1.1), empties the CSR, and replaces the private key and the
  PEM copies in this directory.

Without --json, request and install use every sample device.  Running sign
with --new-ca replaces the sample CA, so request and install every device.
These are for testing only, the private keys are not protected.

Needs the 'cryptography' package.
"""

import argparse
import datetime
import json
import os
import sys
from typing import List, Optional, Tuple

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from bacpypes3.sc.cari import (
    NOTES_LIMIT,
    ROOT,
    CARIError,
    CARIFile,
    bacnet_uri,
)
from bacpypes3.sc.certificate import (
    PENDING_KEY_SUFFIX,
    CertificateError,
    certificate_pem,
    certificate_signing_request,
    check_operational_certificate,
    csr_subject,
    generate_private_key,
    identity_uris,
    load_certificate,
    load_private_key,
    private_key_pem,
    write_private_key,
)

HERE = os.path.dirname(os.path.abspath(__file__))

# the sample devices, see make-certs.py
SAMPLE_JSON = (
    "sc-hub.json",
    "sc-failover-hub.json",
    "sc-node.json",
    "sc-router-1.json",
    "sc-router-2.json",
    "sc-direct-a.json",
    "sc-direct-b.json",
)

# a new private key waits here until its certificate is installed, the same
# file a running device uses for GENERATE_CSR_FILE
PENDING = PENDING_KEY_SUFFIX


#
#   the sample devices
#


class Device:
    """A sample JSON file, the device and its secure-connect network port."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.name = os.path.splitext(os.path.basename(path))[0]
        with open(path) as file:
            self.config = json.load(file)

        objects = self.config["application"]
        self.objects = {obj["object-identifier"]: obj for obj in objects}
        (device,) = [
            obj for obj in objects if obj["object-identifier"].startswith("device,")
        ]
        self.instance = int(device["object-identifier"].split(",")[1])
        self.device_uuid = device.get("device-uuid")

        ports = [
            obj
            for obj in objects
            if obj["object-identifier"].startswith("network-port,")
        ]
        sc_ports = [obj for obj in ports if obj.get("network-type") == "secure-connect"]
        if len(sc_ports) != 1:
            raise RuntimeError(f"{path}: one secure-connect network port expected")
        self.port = sc_ports[0]
        self.port_id = self.port["object-identifier"].split(",")[1]

        # a device with more than one network port routes between them, the
        # hub function is a property of the port (Clauses 17.3, AA.2.1.1)
        self.router = len(ports) > 1
        self.hub = bool(self.port.get("sc-hub-function-enable"))

        # the private key is not a BACnet object, see the README
        key_name = self.config["BACpypes"]["sc_private_key"]
        self.key_path = os.path.join(os.path.dirname(os.path.abspath(path)), key_name)

    def file_object(self, objid: str) -> dict:
        obj = self.objects.get(objid)
        if (obj is None) or (not objid.startswith("file,")):
            raise RuntimeError(f"{self.path}: no file object {objid}")
        return obj

    def set_file(self, objid: str, pem: Optional[bytes]) -> None:
        lines = pem.decode("ascii").splitlines() if pem else []
        self.file_object(objid)["file-data"] = lines

    def operational_certificate(self) -> Optional[x509.Certificate]:
        lines = self.file_object(self.port["operational-certificate-file"]).get(
            "file-data", []
        )
        return load_certificate("\n".join(lines))

    def save(self) -> None:
        with open(self.path, "w") as file:
            json.dump(self.config, file, indent=4)
            file.write("\n")


def subject_name(device: Device) -> x509.Name:
    """The subject of the CSR, the one in the active operational certificate,
    otherwise a globally unique one (Clause 12.56)."""
    unique = device.device_uuid or device.name
    return csr_subject(
        device.operational_certificate(),
        f"BACnet/SC sample device {device.instance} {unique} (test only)",
        organization="BACpypes3 samples",
    )


#
#   request
#


def make_request(
    devices: List[Device], *, include_keys: bool = False, notes: Optional[str] = None
) -> bytes:
    """Generate a new key and CSR for each device, put the CSR in the device's
    CSR File object, and return the request file (Clause AA.2.1.1)."""
    instances = [device.instance for device in devices]
    if len(set(instances)) != len(instances):
        raise RuntimeError("two JSON files have the same device instance")

    cari = CARIFile()
    try:
        cari.set_notes("request-notes.txt", notes)
    except ValueError as err:
        raise RuntimeError(str(err)) from None

    for device in devices:
        key = generate_private_key()
        csr_pem = certificate_signing_request(key, subject_name(device))
        cari.add_request(
            device.instance,
            device.port_id,
            device.name,
            csr_pem,
            router=device.router,
            hub=device.hub,
            private_key=private_key_pem(key) if include_keys else None,
        )

        write_private_key(device.key_path + PENDING, private_key_pem(key))
        device.set_file(device.port["certificate-signing-request-file"], csr_pem)
        device.save()
        print(
            f"{device.name}: device,{device.instance} port-{device.port_id}", flush=True
        )

    return cari.to_bytes()


#
#   sign, the test CA
#


def make_ca(days: int) -> Tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    """A new signing CA, the same as make-certs.py."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "BACpypes3 samples"),
            x509.NameAttribute(
                NameOID.COMMON_NAME, "BACnet/SC sample signing CA (test only)"
            ),
        ]
    )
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


def issue(
    csr: x509.CertificateSigningRequest,
    uri: str,
    ca_certificate: x509.Certificate,
    ca_key,
    days: int,
) -> x509.Certificate:
    """An operational certificate for a CSR, directly signed by the CA
    (Clause AB.7.4.1), with the extensions of make-certs.py and the device
    identity (Clause 17.3)."""
    now = datetime.datetime.now(datetime.timezone.utc)
    public_key = csr.public_key()
    return (
        x509.CertificateBuilder()
        .subject_name(csr.subject)
        .issuer_name(ca_certificate.subject)
        .public_key(public_key)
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
                key_agreement=isinstance(public_key, ec.EllipticCurvePublicKey),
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
            x509.SubjectKeyIdentifier.from_public_key(public_key), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )


def sign_request(
    request: bytes,
    ca_certificate: x509.Certificate,
    ca_key,
    *,
    days: int = 3650,
    notes: Optional[str] = None,
) -> Tuple[bytes, List[str]]:
    """Sign the CSRs of a request file, return the response file and the
    lines of its errors.txt (Clause AA.2.1.2)."""
    cari = CARIFile.from_bytes(request)
    ports = cari.ports()

    # these come from the CA, any in the request are replaced or deleted
    for name in ("response-notes.txt", "errors.txt", "issuer/"):
        cari.remove(f"{ROOT}{name}")
    for port in ports:
        for string in cari.port_files(port, "opr"):
            cari.remove(f"{port.path}opr-{string}.pem")

    errors = []
    signed = 0
    for port in ports:
        requests = cari.port_files(port, "csr")
        if len(requests) != 1:
            errors.append(f"{port.label}\t{len(requests)} CSR files, one expected")
            continue
        ((string, data),) = requests.items()
        try:
            csr = x509.load_pem_x509_csr(data)
        except ValueError as err:
            errors.append(f"{port.label}\tcsr-{string}.pem is not a PEM CSR: {err}")
            continue
        if not csr.is_signature_valid:
            errors.append(f"{port.label}\tcsr-{string}.pem signature is not valid")
            continue
        if not len(csr.subject):
            errors.append(f"{port.label}\tcsr-{string}.pem has no subject")
            continue

        uri = bacnet_uri(port.instance, port.router, port.hub)
        certificate = issue(csr, uri, ca_certificate, ca_key, days)
        cari.add_file(f"{port.path}opr-{string}.pem", certificate_pem(certificate))
        signed += 1

    cari.add_file(f"{ROOT}issuer/iss-1.pem", certificate_pem(ca_certificate))
    if errors:
        cari.add_file(f"{ROOT}errors.txt", ("\n".join(errors) + "\n").encode("utf-8"))
    if notes is None:
        common_name = ca_certificate.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        notes = (
            f"Signed {signed} of {len(ports)} certificate signing requests"
            f" with {common_name[0].value if common_name else 'the CA'}.\n"
        )
    if len(notes.encode("utf-8")) > NOTES_LIMIT:
        raise RuntimeError("the response notes are limited to 10 kilobytes")
    cari.add_file(f"{ROOT}response-notes.txt", notes.encode("utf-8"))

    return cari.to_bytes(), errors


#
#   install
#


def install_response(response: bytes, devices: List[Device]) -> List[str]:
    """Install the certificates of a response file into the devices, return
    the names of the devices that were updated."""
    cari = CARIFile.from_bytes(response)
    ports = {(port.instance, port.port_id): port for port in cari.ports()}

    notes = cari.text(f"{ROOT}response-notes.txt")
    if notes:
        print(f"response notes: {notes.strip()}", flush=True)
    errors = cari.text(f"{ROOT}errors.txt")
    for line in (errors or "").splitlines():
        print("error:", line.replace("\t", " "), flush=True)

    # at least one and at most two issuer certificates (Clause AA.2.1.2)
    if f"{ROOT}issuer/iss-1.pem" not in cari.files:
        raise CARIError("no issuer/iss-1.pem")
    issuers = cari.issuers
    for name, data in zip(("iss-1.pem", "iss-2.pem"), issuers):
        if load_certificate(data) is None:
            raise CARIError(f"issuer/{name} is not a PEM certificate")

    updated = []
    for device in devices:
        port = ports.get((device.instance, device.port_id))
        if port is None:
            print(f"{device.name}: not in the response", flush=True)
            continue
        certificates = cari.port_files(port, "opr")
        if not certificates:
            print(f"{device.name}: no certificate", flush=True)
            continue
        ((string, data),) = certificates.items()

        # the new private key, from the response file or kept by request
        keys = cari.port_files(port, "key")
        if string in keys:
            key_data = keys[string]
        elif os.path.exists(device.key_path + PENDING):
            with open(device.key_path + PENDING, "rb") as file:
                key_data = file.read()
        else:
            print(f"{device.name}: no private key for opr-{string}.pem", flush=True)
            continue
        # the checks of a new Operational_Certificate_File, the same as a
        # device makes: for the key, directly signed by one of the issuers,
        # and valid now (Clauses 12.56 and AB.7.4.1)
        try:
            check_operational_certificate(data, [key_data], issuers)
        except CertificateError as err:
            print(f"{device.name}: opr-{string}.pem {err.reason}", flush=True)
            continue
        certificate = load_certificate(data)
        key = load_private_key(key_data)

        device.set_file(device.port["operational-certificate-file"], data)
        issuer_files = device.port["issuer-certificate-files"]
        for i, objid in enumerate(issuer_files):
            device.set_file(objid, issuers[i] if i < len(issuers) else None)
        if len(issuers) > len(issuer_files):
            print(f"{device.name}: no File object for issuer/iss-2.pem", flush=True)
        device.set_file(device.port["certificate-signing-request-file"], None)
        device.save()

        write_private_key(device.key_path, private_key_pem(key))
        if os.path.exists(device.key_path + PENDING):
            os.remove(device.key_path + PENDING)
        if device.key_path.endswith("-key.pem"):
            with open(device.key_path[: -len("-key.pem")] + ".pem", "wb") as file:
                file.write(data)

        print(
            f"{device.name}: installed {' '.join(identity_uris(certificate))}".rstrip(),
            flush=True,
        )
        updated.append(device.name)

    # the issuers, for other implementations to trust
    if updated:
        directory = os.path.dirname(os.path.abspath(devices[0].path))
        with open(os.path.join(directory, "ca.pem"), "wb") as file:
            file.write(b"".join(issuers))

    return updated


#
#   command line
#


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    commands = parser.add_subparsers(dest="command", required=True)

    def json_argument(command):
        command.add_argument(
            "--json",
            action="append",
            help="a device JSON file, may be repeated, default every sample device",
        )

    request = commands.add_parser("request", help="make a request file")
    json_argument(request)
    request.add_argument(
        "--include-keys",
        action="store_true",
        help="put the private keys in the request file too",
    )
    request.add_argument("--notes", help="text of request-notes.txt")
    request.add_argument(
        "-o", "--output", default="cari-request.zip", help="default cari-request.zip"
    )

    sign = commands.add_parser("sign", help="sign a request file with the test CA")
    sign.add_argument("request", help="the request file")
    sign.add_argument(
        "--ca",
        default=os.path.join(HERE, "ca.pem"),
        help="CA certificate, default ca.pem",
    )
    sign.add_argument(
        "--ca-key",
        default=os.path.join(HERE, "ca-key.pem"),
        help="CA private key, default ca-key.pem",
    )
    sign.add_argument(
        "--new-ca",
        action="store_true",
        help="make a new CA and write --ca and --ca-key",
    )
    sign.add_argument(
        "--days", type=int, default=3650, help="validity period (default 3650)"
    )
    sign.add_argument("--notes", help="text of response-notes.txt")
    sign.add_argument(
        "-o", "--output", default="cari-response.zip", help="default cari-response.zip"
    )

    install = commands.add_parser("install", help="install a response file")
    install.add_argument("response", help="the response file")
    json_argument(install)

    args = parser.parse_args()

    def devices() -> List[Device]:
        paths = args.json or [os.path.join(HERE, name) for name in SAMPLE_JSON]
        return [Device(path) for path in paths]

    try:
        if args.command == "request":
            data = make_request(
                devices(), include_keys=args.include_keys, notes=args.notes
            )
            with open(args.output, "wb") as file:
                file.write(data)
            print("wrote", args.output)

        elif args.command == "sign":
            if args.new_ca:
                ca_certificate, ca_key = make_ca(args.days)
                with open(args.ca, "wb") as file:
                    file.write(certificate_pem(ca_certificate))
                write_private_key(args.ca_key, private_key_pem(ca_key))
                print("wrote", args.ca, args.ca_key)
            else:
                if not os.path.exists(args.ca_key):
                    sys.exit(
                        f"no CA private key {args.ca_key}, make-certs.py doesn't keep"
                        " one, use --new-ca to make a new CA"
                    )
                with open(args.ca, "rb") as file:
                    ca_certificate = x509.load_pem_x509_certificate(file.read())
                with open(args.ca_key, "rb") as file:
                    ca_key = load_private_key(file.read())

            with open(args.request, "rb") as file:
                request_data = file.read()
            data, errors = sign_request(
                request_data, ca_certificate, ca_key, days=args.days, notes=args.notes
            )
            for line in errors:
                print("error:", line.replace("\t", " "))
            with open(args.output, "wb") as file:
                file.write(data)
            print("wrote", args.output)

        elif args.command == "install":
            with open(args.response, "rb") as file:
                response_data = file.read()
            if not install_response(response_data, devices()):
                sys.exit("nothing installed")

    except CARIError as err:
        sys.exit(f"invalid CARI file: {err}")


if __name__ == "__main__":
    main()
