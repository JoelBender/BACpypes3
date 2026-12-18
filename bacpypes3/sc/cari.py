"""
Certificate Authority Requirements Interchange Files

The CARI file format of Annex AA.2: a zip file of a 'cert1/' folder that
carries the certificate signing requests of the BACnet/SC network ports of
one or more devices to a site certificate authority, and the operational and
issuer certificates back.  The exchange itself is out-of-band.

    cert1/
        vendor-data                 optional, at most 1 megabyte
        request-notes.txt           optional, at most 10 kilobytes
        response-notes.txt          from the CA, optional
        errors.txt                  from the CA, a line for each CSR it
                                    couldn't sign
        device-<instance>/
            router/                 empty, the device is a router
            port-<id>/
                hub/                empty, the port has a hub function
                csr-<string>.pem    the PKCS #10 certificate signing request
                key-<string>.pem    optional, the private key, ignored by
                                    the CA
                opr-<string>.pem    from the CA, the operational certificate
        issuer/                     from the CA
            iss-1.pem
            iss-2.pem               optional

The folders also say what device identity the CA should put in the Subject
Alternative Name of the certificate (Clause 17.3), see bacnet_uri().  This
module only reads, checks and writes the files, it doesn't need the
'cryptography' package.
"""

from __future__ import annotations

import io
import zipfile
from typing import Callable, Dict, List, Optional, Set

from ..debugging import ModuleLogger, bacpypes_debugging

# some debugging
_debug = 0
_log = ModuleLogger(globals())

# the root folder of a CARI file (Clause AA.2.1.1)
ROOT = "cert1/"

# characters that are not allowed in a '<id>' or a '<string>'
FORBIDDEN = set('<>:"/\\|?*')

# size limits of the optional files
VENDOR_DATA_LIMIT = 1024 * 1024
NOTES_LIMIT = 10 * 1024

# the largest device instance
MAX_INSTANCE = 4194302

# the files of the root folder
ROOT_FILES = ("vendor-data", "request-notes.txt", "response-notes.txt", "errors.txt")

# the files of a port folder
PORT_FILE_PREFIXES = ("csr", "key", "opr")


class CARIError(ValueError):
    """The file is not a valid CARI file."""


def valid_name(text: str) -> bool:
    """A '<id>' or '<string>' of the file format (Clause AA.2.1.1)."""
    return bool(text) and text.isprintable() and not (set(text) & FORBIDDEN)


def bacnet_uri(instance: int, router: bool = False, hub: bool = False) -> str:
    """The device identity URI of the Subject Alternative Name of an
    operational certificate, with the permission to relay identities as
    query parameters (Clause 17.3), e.g. 'bacnet://992?router'."""
    parameters = [name for name, flag in (("router", router), ("hub", hub)) if flag]
    if parameters:
        return f"bacnet://{instance}?" + "&".join(parameters)
    return f"bacnet://{instance}"


class Port:
    """A 'device-<instance>/port-<id>/' folder."""

    def __init__(
        self, instance: int, port_id: str, path: str, *, router: bool, hub: bool
    ) -> None:
        self.instance = instance
        self.port_id = port_id
        self.path = path
        self.router = router
        self.hub = hub

    @property
    def identity(self) -> str:
        """The device identity URI for the certificate of this port."""
        return bacnet_uri(self.instance, self.router, self.hub)

    @property
    def label(self) -> str:
        """The start of an errors.txt line (Clause AA.2.1.2)."""
        return f"device-{self.instance}\tport-{self.port_id}"

    def __repr__(self) -> str:
        return f"<Port {self.path}>"


@bacpypes_debugging
class CARIFile:
    """
    The folders and files of a CARI file, by their path in the zip file, every
    path starting with 'cert1/' and every folder ending with '/'.
    """

    _debug: Callable[..., None]

    def __init__(self) -> None:
        self.folders: Set[str] = {ROOT}
        self.files: Dict[str, bytes] = {}

    #
    #   building
    #

    def add_folder(self, path: str) -> None:
        """Add a folder and its parent folders."""
        parts = path.rstrip("/").split("/")
        for i in range(1, len(parts) + 1):
            self.folders.add("/".join(parts[:i]) + "/")

    def add_file(self, path: str, data: bytes) -> None:
        self.add_folder(path.rsplit("/", 1)[0] + "/")
        self.files[path] = bytes(data)

    def remove(self, path: str) -> None:
        """Remove a file, or a folder and everything in it."""
        for name in [name for name in self.files if name.startswith(path)]:
            del self.files[name]
        for name in [name for name in self.folders if name.startswith(path)]:
            self.folders.discard(name)

    def add_request(
        self,
        instance: int,
        port_id: str,
        string: str,
        csr: bytes,
        *,
        router: bool = False,
        hub: bool = False,
        private_key: Optional[bytes] = None,
    ) -> Port:
        """Add the certificate signing request of a port (Clause AA.2.1.1),
        and the private key if it is given."""
        if not (0 <= instance <= MAX_INSTANCE):
            raise ValueError(f"device instance out of range: {instance}")
        if not valid_name(port_id):
            raise ValueError(f"invalid port id: {port_id!r}")
        if not valid_name(string):
            raise ValueError(f"invalid name: {string!r}")

        device_folder = f"{ROOT}device-{instance}/"
        port_folder = f"{device_folder}port-{port_id}/"
        if port_folder in self.folders:
            raise ValueError(f"{port_folder} is already in the file")
        self.add_folder(port_folder)
        if router:
            self.add_folder(f"{device_folder}router/")
        if hub:
            self.add_folder(f"{port_folder}hub/")
        self.add_file(f"{port_folder}csr-{string}.pem", csr)
        if private_key is not None:
            self.add_file(f"{port_folder}key-{string}.pem", private_key)
        return Port(
            instance,
            port_id,
            port_folder,
            router=router or self._router(instance),
            hub=hub,
        )

    def _router(self, instance: int) -> bool:
        return f"{ROOT}device-{instance}/router/" in self.folders

    def set_notes(self, name: str, text: Optional[str]) -> None:
        """Set request-notes.txt or response-notes.txt, or remove it."""
        if name not in ("request-notes.txt", "response-notes.txt"):
            raise ValueError(f"not a notes file: {name}")
        if not text:
            self.remove(f"{ROOT}{name}")
            return
        data = text.encode("utf-8")
        if len(data) > NOTES_LIMIT:
            raise ValueError(f"{name} is limited to 10 kilobytes")
        self.add_file(f"{ROOT}{name}", data)

    #
    #   reading
    #

    def text(self, path: str) -> Optional[str]:
        """A text file, all of them are UTF-8 (Clause AA.2.1)."""
        data = self.files.get(path)
        if data is None:
            return None
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            raise CARIError(f"{path} is not UTF-8") from None

    @property
    def notes(self) -> Dict[str, str]:
        """The request and response notes that are present."""
        notes = {}
        for name in ("request-notes.txt", "response-notes.txt"):
            text = self.text(f"{ROOT}{name}")
            if text is not None:
                notes[name] = text
        return notes

    @property
    def errors(self) -> List[List[str]]:
        """The lines of errors.txt, each a list of 'device-<instance>',
        'port-<id>' and an optional description (Clause AA.2.1.2)."""
        text = self.text(f"{ROOT}errors.txt") or ""
        return [line.split("\t", 2) for line in text.splitlines() if line]

    @property
    def issuers(self) -> List[bytes]:
        """The issuer certificates of a response, iss-1.pem first."""
        return [
            self.files[path]
            for path in (f"{ROOT}issuer/iss-1.pem", f"{ROOT}issuer/iss-2.pem")
            if path in self.files
        ]

    def ports(self) -> List[Port]:
        """The port folders, after checking that the file contains only the
        folders and files of the format (Clause AA.2.1)."""
        ports: List[Port] = []
        for path in sorted(self.folders | set(self.files)):
            if path == ROOT:
                continue
            parts = path[len(ROOT) :].rstrip("/").split("/")
            is_folder = path in self.folders

            if len(parts) == 1:
                (name,) = parts
                if not is_folder:
                    if name not in ROOT_FILES:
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
                instance = int(parts[0][7:])
                ports.append(
                    Port(
                        instance,
                        name[5:],
                        path,
                        router=self._router(instance),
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
                    name.startswith(prefix + "-")
                    and name.endswith(".pem")
                    and valid_name(name[len(prefix) + 1 : -4])
                    for prefix in PORT_FILE_PREFIXES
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

    def port(self, instance: int, port_id: str) -> Optional[Port]:
        """The folder of a port, if it is in the file."""
        for port in self.ports():
            if (port.instance == instance) and (port.port_id == port_id):
                return port
        return None

    def port_files(self, port: Port, prefix: str) -> Dict[str, bytes]:
        """The '<prefix>-<string>.pem' files of a port by their string, the
        prefix is 'csr', 'key' or 'opr'."""
        found = {}
        for path, data in self.files.items():
            name = path[len(port.path) :]
            if (
                path.startswith(port.path)
                and ("/" not in name)
                and name.startswith(prefix + "-")
                and name.endswith(".pem")
            ):
                found[name[len(prefix) + 1 : -4]] = data
        return found

    #
    #   zip files
    #

    def to_bytes(self) -> bytes:
        """The zip file, with an entry for every folder, so the empty 'router/'
        and 'hub/' folders are kept."""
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
    def from_bytes(cls, data: bytes) -> CARIFile:
        """Read a zip file.  Nothing is extracted, every entry has to be in
        the 'cert1/' folder."""
        cari = cls()
        cari.folders.clear()
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as err:
            raise CARIError(f"not a zip file: {err}") from None
        with archive:
            for info in archive.infolist():
                path = info.filename
                if (
                    (not path.startswith(ROOT))
                    or ("\\" in path)
                    or ("/../" in path)
                    or ("//" in path)
                ):
                    raise CARIError(f"{path!r} is not in the {ROOT!r} folder")
                if info.is_dir():
                    cari.add_folder(path)
                else:
                    cari.add_file(path, archive.read(info))
        if ROOT not in cari.folders:
            raise CARIError(f"no {ROOT!r} folder")
        return cari
