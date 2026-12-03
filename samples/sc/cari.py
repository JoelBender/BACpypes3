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
import io
import json
import os
import sys
import zipfile
from typing import Dict, List, Optional, Set, Tuple

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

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

# the root folder of a CARI file (Clause AA.2.1.1)
ROOT = "cert1/"

# characters that are not allowed in a '<id>' or a '<string>'
FORBIDDEN = set('<>:"/\\|?*')

# size limits of the optional files
VENDOR_DATA_LIMIT = 1024 * 1024
NOTES_LIMIT = 10 * 1024

# the largest device instance
MAX_INSTANCE = 4194302

# a new private key waits here until its certificate is installed
PENDING = ".pending"


class CARIError(ValueError):
    """The file is not a valid CARI file."""


def valid_name(text: str) -> bool:
    """A '<id>' or '<string>' of the file format (Clause AA.2.1.1)."""
    return bool(text) and text.isprintable() and not (set(text) & FORBIDDEN)


def bacnet_uri(instance: int, router: bool, hub: bool) -> str:
    """The device identity URI of the Subject Alternative Name, with the
    permission to relay identities (Clause 17.3)."""
    parameters = [name for name, flag in (("router", router), ("hub", hub)) if flag]
    if parameters:
        return f"bacnet://{instance}?" + "&".join(parameters)
    return f"bacnet://{instance}"


def identity_uris(certificate: x509.Certificate) -> List[str]:
    """The URIs of the Subject Alternative Name, e.g. 'bacnet://992?router'."""
    try:
        extension = certificate.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        )
    except x509.ExtensionNotFound:
        return []
    return extension.value.get_values_for_type(x509.UniformResourceIdentifier)


def certificate_pem(certificate: x509.Certificate) -> bytes:
    return certificate.public_bytes(serialization.Encoding.PEM)


def key_pem(key) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def public_key_bytes(key) -> bytes:
    return key.public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )


def write_private(path: str, data: bytes) -> None:
    """Write a private key readable only by its owner."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as file:
        file.write(data)
    os.chmod(path, 0o600)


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

    @property
    def device_folder(self) -> str:
        return f"{ROOT}device-{self.instance}/"

    @property
    def port_folder(self) -> str:
        return f"{self.device_folder}port-{self.port_id}/"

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
        if not lines:
            return None
        try:
            return x509.load_pem_x509_certificate("\n".join(lines).encode("ascii"))
        except ValueError:
            return None

    def save(self) -> None:
        with open(self.path, "w") as file:
            json.dump(self.config, file, indent=4)
            file.write("\n")


def subject_name(device: Device) -> x509.Name:
    """The subject of the CSR, the one in the active operational certificate,
    otherwise a globally unique one (Clause 12.56)."""
    certificate = device.operational_certificate()
    if (certificate is not None) and len(certificate.subject):
        return certificate.subject
    unique = device.device_uuid or device.name
    return x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "BACpypes3 samples"),
            x509.NameAttribute(
                NameOID.COMMON_NAME,
                f"BACnet/SC sample device {device.instance} {unique} (test only)",
            ),
        ]
    )


#
#   reading and writing CARI files (Clause AA.2.1)
#


class CARIFile:
    """The folders and files of a CARI file, by their path in the zip file,
    every path starting with 'cert1/' and every folder ending with '/'."""

    def __init__(self) -> None:
        self.folders: Set[str] = set()
        self.files: Dict[str, bytes] = {}

    def add_folder(self, path: str) -> None:
        # the parent folders too
        parts = path.rstrip("/").split("/")
        for i in range(1, len(parts) + 1):
            self.folders.add("/".join(parts[:i]) + "/")

    def add_file(self, path: str, data: bytes) -> None:
        self.add_folder(path.rsplit("/", 1)[0] + "/")
        self.files[path] = data

    def remove(self, path: str) -> None:
        """Remove a file, or a folder and everything in it."""
        for name in [name for name in self.files if name.startswith(path)]:
            del self.files[name]
        for name in [name for name in self.folders if name.startswith(path)]:
            self.folders.discard(name)

    def text(self, path: str) -> Optional[str]:
        data = self.files.get(path)
        if data is None:
            return None
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            raise CARIError(f"{path} is not UTF-8") from None

    def to_bytes(self) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(self.folders | set(self.files)):
                if path in self.folders:
                    info = zipfile.ZipInfo(path)
                    info.external_attr = (0o40755 << 16) | 0x10
                    archive.writestr(info, b"")
                else:
                    archive.writestr(path, self.files[path])
        return buffer.getvalue()

    @classmethod
    def from_bytes(cls, data: bytes) -> "CARIFile":
        cari = cls()
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as err:
            raise CARIError(f"not a zip file: {err}") from None
        with archive:
            for info in archive.infolist():
                path = info.filename
                if not path.startswith(ROOT) or ("\\" in path) or ("/../" in path):
                    raise CARIError(f"{path!r} is not in the {ROOT!r} folder")
                if info.is_dir():
                    cari.add_folder(path)
                else:
                    cari.add_file(path, archive.read(info))
        if ROOT not in cari.folders:
            raise CARIError(f"no {ROOT!r} folder")
        return cari

    def ports(self) -> List["Port"]:
        """The port folders, after checking that the file contains only the
        folders and files of the format (Clause AA.2.1)."""
        root_files = {
            "vendor-data",
            "request-notes.txt",
            "response-notes.txt",
            "errors.txt",
        }
        ports: List[Port] = []
        for path in sorted(self.folders | set(self.files)):
            parts = path[len(ROOT) :].rstrip("/").split("/")
            is_folder = path in self.folders
            if path == ROOT:
                continue

            if len(parts) == 1:
                (name,) = parts
                if not is_folder:
                    if name not in root_files:
                        raise CARIError(f"unexpected file {path}")
                elif name == "issuer":
                    continue
                elif not name.startswith("device-") or not name[7:].isdigit():
                    raise CARIError(f"unexpected folder {path}")
                elif int(name[7:]) > MAX_INSTANCE:
                    raise CARIError(f"device instance out of range: {path}")

            elif parts[0] == "issuer":
                if (
                    (len(parts) != 2)
                    or is_folder
                    or (parts[1] not in ("iss-1.pem", "iss-2.pem"))
                ):
                    raise CARIError(f"unexpected issuer entry {path}")

            elif len(parts) == 2:
                name = parts[1]
                if not is_folder:
                    raise CARIError(f"unexpected file {path}")
                if name == "router":
                    continue
                if not name.startswith("port-") or not valid_name(name[5:]):
                    raise CARIError(f"unexpected folder {path}")
                device_folder = f"{ROOT}{parts[0]}/"
                ports.append(
                    Port(
                        int(parts[0][7:]),
                        name[5:],
                        path,
                        router=f"{device_folder}router/" in self.folders,
                        hub=f"{path}hub/" in self.folders,
                    )
                )

            elif len(parts) == 3:
                name = parts[2]
                if parts[1] == "router":
                    raise CARIError(f"the router folder is not empty: {path}")
                if is_folder:
                    if name != "hub":
                        raise CARIError(f"unexpected folder {path}")
                elif not any(
                    name.startswith(prefix)
                    and name.endswith(".pem")
                    and valid_name(name[4:-4])
                    for prefix in ("csr-", "key-", "opr-")
                ):
                    raise CARIError(f"unexpected file {path}")

            else:
                raise CARIError(f"unexpected entry {path}")

        # one or more device folders, each with one or more port folders
        devices = {
            path
            for path in self.folders
            if path.startswith(f"{ROOT}device-") and (path.count("/") == 2)
        }
        if not devices:
            raise CARIError("no device folders")
        for path in sorted(devices):
            if not any(port.path.startswith(path) for port in ports):
                raise CARIError(f"no port folders in {path}")

        vendor_data = self.files.get(f"{ROOT}vendor-data")
        if (vendor_data is not None) and (len(vendor_data) > VENDOR_DATA_LIMIT):
            raise CARIError("vendor-data is larger than 1 megabyte")
        for name in ("request-notes.txt", "response-notes.txt"):
            data = self.files.get(f"{ROOT}{name}")
            if (data is not None) and (len(data) > NOTES_LIMIT):
                raise CARIError(f"{name} is larger than 10 kilobytes")
        return ports

    def port_files(self, port: "Port", prefix: str) -> Dict[str, bytes]:
        """The '<prefix>-<string>.pem' files of a port, by their string."""
        found = {}
        for path, data in self.files.items():
            if path.startswith(port.path) and "/" not in path[len(port.path) :]:
                name = path[len(port.path) :]
                if name.startswith(prefix + "-"):
                    found[name[len(prefix) + 1 : -4]] = data
        return found


class Port:
    """A 'device-<instance>/port-<id>/' folder."""

    def __init__(
        self, instance: int, port_id: str, path: str, *, router: bool, hub: bool
    ):
        self.instance = instance
        self.port_id = port_id
        self.path = path
        self.router = router
        self.hub = hub

    @property
    def label(self) -> str:
        return f"device-{self.instance}\tport-{self.port_id}"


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
    cari.add_folder(ROOT)
    if notes:
        if len(notes.encode("utf-8")) > NOTES_LIMIT:
            raise RuntimeError("the request notes are limited to 10 kilobytes")
        cari.add_file(f"{ROOT}request-notes.txt", notes.encode("utf-8"))

    for device in devices:
        key = ec.generate_private_key(ec.SECP256R1())
        csr = (
            x509.CertificateSigningRequestBuilder()
            .subject_name(subject_name(device))
            .sign(key, hashes.SHA256())
        )
        csr_pem = csr.public_bytes(serialization.Encoding.PEM)

        cari.add_folder(device.port_folder)
        if device.router:
            cari.add_folder(f"{device.device_folder}router/")
        if device.hub:
            cari.add_folder(f"{device.port_folder}hub/")
        cari.add_file(f"{device.port_folder}csr-{device.name}.pem", csr_pem)
        if include_keys:
            cari.add_file(f"{device.port_folder}key-{device.name}.pem", key_pem(key))

        write_private(device.key_path + PENDING, key_pem(key))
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
    issuers = []
    for name in ("iss-1.pem", "iss-2.pem"):
        data = cari.files.get(f"{ROOT}issuer/{name}")
        if data is None:
            continue
        try:
            issuers.append((data, x509.load_pem_x509_certificate(data)))
        except ValueError as err:
            raise CARIError(f"issuer/{name} is not a PEM certificate: {err}") from None
    if f"{ROOT}issuer/iss-1.pem" not in cari.files:
        raise CARIError("no issuer/iss-1.pem")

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
        certificate = x509.load_pem_x509_certificate(data)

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
        key = serialization.load_pem_private_key(key_data, password=None)
        if public_key_bytes(key.public_key()) != public_key_bytes(
            certificate.public_key()
        ):
            print(f"{device.name}: opr-{string}.pem is not for this key", flush=True)
            continue

        # directly signed by one of the issuers (Clause AB.7.4.1)
        for _, issuer in issuers:
            try:
                certificate.verify_directly_issued_by(issuer)
                break
            except (ValueError, TypeError, InvalidSignature):
                pass
        else:
            print(
                f"{device.name}: opr-{string}.pem is not signed by an issuer",
                flush=True,
            )
            continue

        device.set_file(device.port["operational-certificate-file"], data)
        issuer_files = device.port["issuer-certificate-files"]
        for i, objid in enumerate(issuer_files):
            device.set_file(objid, issuers[i][0] if i < len(issuers) else None)
        if len(issuers) > len(issuer_files):
            print(f"{device.name}: no File object for issuer/iss-2.pem", flush=True)
        device.set_file(device.port["certificate-signing-request-file"], None)
        device.save()

        write_private(device.key_path, key_pem(key))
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
            file.write(b"".join(data for data, _ in issuers))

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
                write_private(args.ca_key, key_pem(ca_key))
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
                    ca_key = serialization.load_pem_private_key(
                        file.read(), password=None
                    )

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
