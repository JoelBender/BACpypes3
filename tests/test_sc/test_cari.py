#!/usr/bin/env python

"""
Test the BACnet/SC CARI sample
------------------------------

samples/sc/cari.py makes a Certificate Authority Requirements Interchange
request file (Clause AA.2.1.1) for the sample devices, signs it as a test CA
(Clause AA.2.1.2), and installs the response.  Each test works on a copy of
the sample files.
"""

import asyncio
import glob
import io
import json
import os
import shutil
import zipfile

import pytest

x509 = pytest.importorskip("cryptography.x509")

from .test_hub_function import (  # noqa: F401 (the samples fixture)
    SAMPLES,
    close_apps,
    load_sample,
    load_sample_module,
    sample_app,
    samples,
    sc_link_layer,
)


@pytest.fixture
def cari():
    if not os.path.exists(os.path.join(SAMPLES, "cari.py")):
        pytest.skip("samples/sc not found")
    return load_sample_module("cari.py")


@pytest.fixture
def copy(tmp_path):
    """A copy of the sample JSON and PEM files."""
    for pattern in ("*.json", "*.pem"):
        for path in glob.glob(os.path.join(SAMPLES, pattern)):
            shutil.copy(path, tmp_path)
    return tmp_path


def devices(cari, directory, *names):
    names = names or cari.SAMPLE_JSON
    return [cari.Device(str(directory / name)) for name in names]


def names(data):
    return sorted(zipfile.ZipFile(io.BytesIO(data)).namelist())


def read(data, name):
    return zipfile.ZipFile(io.BytesIO(data)).read(name)


def file_data(directory, json_name, objid):
    with open(directory / json_name) as file:
        config = json.load(file)
    (obj,) = [o for o in config["application"] if o["object-identifier"] == objid]
    return obj.get("file-data", [])


def zip_of(entries):
    """A zip file of {path: data}, data None for a folder."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path, data in entries.items():
            archive.writestr(path, b"" if data is None else data)
    return buffer.getvalue()


def test_request(cari, copy):
    request = cari.make_request(devices(cari, copy), notes="for the test")

    # the folders say which devices are routers and which ports have a hub
    # function (Clause AA.2.1.1)
    entries = names(request)
    assert "cert1/request-notes.txt" in entries
    assert "cert1/device-990/port-1/hub/" in entries
    assert "cert1/device-990/port-1/csr-sc-hub.pem" in entries
    assert "cert1/device-992/router/" in entries
    assert "cert1/device-992/port-1/csr-sc-router-1.pem" in entries
    assert not [
        name
        for name in entries
        if name.startswith("cert1/device-991/") and name.endswith(("hub/", "router/"))
    ]
    assert not [name for name in entries if "/key-" in name]

    # the CSR is also in the port's CSR File object, and keeps the subject
    # of the active operational certificate (Clause 12.56)
    csr_pem = read(request, "cert1/device-991/port-1/csr-sc-node.pem")
    assert (
        "\n".join(file_data(copy, "sc-node.json", "file,4")) == csr_pem.decode().strip()
    )
    csr = x509.load_pem_x509_csr(csr_pem)
    with open(copy / "node.pem", "rb") as file:
        assert csr.subject == x509.load_pem_x509_certificate(file.read()).subject

    # the new key waits until the certificate is installed
    assert os.path.exists(copy / "node-key.pem.pending")


async def test_request_sign_install(cari, copy, monkeypatch, samples):
    old_key = (copy / "node-key.pem").read_bytes()
    request = cari.make_request(devices(cari, copy))
    ca_certificate, ca_key = cari.make_ca(30)
    response, errors = cari.sign_request(request, ca_certificate, ca_key, days=30)
    assert errors == []

    # the response has everything in the request, the operational
    # certificates and the issuer (Clause AA.2.1.2)
    entries = names(response)
    assert set(names(request)) <= set(entries)
    assert "cert1/issuer/iss-1.pem" in entries
    assert "cert1/issuer/iss-2.pem" not in entries
    assert "cert1/errors.txt" not in entries
    assert b"Signed 7 of 7" in read(response, "cert1/response-notes.txt")

    # the device identity of Clause 17.3 from the folders
    def uris(path):
        certificate = x509.load_pem_x509_certificate(read(response, path))
        return cari.identity_uris(certificate)

    assert uris("cert1/device-990/port-1/opr-sc-hub.pem") == ["bacnet://990?hub"]
    assert uris("cert1/device-991/port-1/opr-sc-node.pem") == ["bacnet://991"]
    assert uris("cert1/device-992/port-1/opr-sc-router-1.pem") == [
        "bacnet://992?router"
    ]

    assert len(cari.install_response(response, devices(cari, copy))) == 7

    # the certificates are in the File objects, the CSR is cleared, and the
    # new key replaced the old one
    opr = read(response, "cert1/device-991/port-1/opr-sc-node.pem")
    iss = read(response, "cert1/issuer/iss-1.pem")
    assert "\n".join(file_data(copy, "sc-node.json", "file,1")) == opr.decode().strip()
    assert "\n".join(file_data(copy, "sc-node.json", "file,2")) == iss.decode().strip()
    assert file_data(copy, "sc-node.json", "file,3") == []
    assert file_data(copy, "sc-node.json", "file,4") == []
    assert (copy / "node-key.pem").read_bytes() != old_key
    assert (copy / "node.pem").read_bytes() == opr
    assert (copy / "ca.pem").read_bytes() == iss
    assert not glob.glob(str(copy / "*.pending"))

    # the devices connect with their new certificates
    apps = []
    try:
        hub_app = sample_app(
            monkeypatch, *load_sample("sc-hub.json", samples, directory=copy)
        )
        apps.append(hub_app)
        await asyncio.wait_for(sc_link_layer(hub_app).hub_function.listening.wait(), 5)
        node_app = sample_app(
            monkeypatch, *load_sample("sc-node.json", samples, directory=copy)
        )
        apps.append(node_app)
        await asyncio.wait_for(sc_link_layer(node_app).connector.connected.wait(), 5)
        i_ams = await node_app.who_is(990, 990)
        assert [str(i_am.iAmDeviceIdentifier) for i_am in i_ams] == ["device,990"]
    finally:
        await close_apps(apps)


def test_include_keys(cari, copy):
    request = cari.make_request(devices(cari, copy, "sc-node.json"), include_keys=True)
    assert "cert1/device-991/port-1/key-sc-node.pem" in names(request)

    # the CA ignores the key and returns it, install uses it
    os.remove(copy / "node-key.pem.pending")
    response, _ = cari.sign_request(request, *cari.make_ca(30), days=30)
    assert read(response, "cert1/device-991/port-1/key-sc-node.pem") == read(
        request, "cert1/device-991/port-1/key-sc-node.pem"
    )
    assert cari.install_response(response, devices(cari, copy, "sc-node.json")) == [
        "sc-node"
    ]
    assert (copy / "node-key.pem").read_bytes() == read(
        request, "cert1/device-991/port-1/key-sc-node.pem"
    )


def test_sign_errors(cari, copy, capsys):
    request = cari.make_request(devices(cari, copy, "sc-node.json", "sc-hub.json"))

    # a CSR that isn't one
    cari_file = cari.CARIFile.from_bytes(request)
    cari_file.files["cert1/device-991/port-1/csr-sc-node.pem"] = b"not a CSR"
    response, errors = cari.sign_request(
        cari_file.to_bytes(), *cari.make_ca(30), days=30
    )

    # a tab separated line for the port without a certificate
    assert len(errors) == 1
    assert errors[0].startswith("device-991\tport-1\t")
    assert read(response, "cert1/errors.txt").decode() == errors[0] + "\n"
    assert "cert1/device-991/port-1/opr-sc-node.pem" not in names(response)
    assert "cert1/device-990/port-1/opr-sc-hub.pem" in names(response)
    assert b"Signed 1 of 2" in read(response, "cert1/response-notes.txt")

    # install skips that device and keeps its certificate and pending key
    before = file_data(copy, "sc-node.json", "file,1")
    updated = cari.install_response(
        response, devices(cari, copy, "sc-node.json", "sc-hub.json")
    )
    assert updated == ["sc-hub"]
    assert file_data(copy, "sc-node.json", "file,1") == before
    assert os.path.exists(copy / "node-key.pem.pending")
    output = capsys.readouterr().out
    assert "error: device-991 port-1" in output
    assert "sc-node: no certificate" in output


def test_sign_replaces_response_files(cari, copy):
    """Response files that are already in the request are replaced or
    deleted (Clause AA.2.1.2)."""
    request = cari.make_request(devices(cari, copy, "sc-node.json"))
    cari_file = cari.CARIFile.from_bytes(request)
    cari_file.add_file("cert1/errors.txt", b"old\n")
    cari_file.add_file("cert1/issuer/iss-2.pem", b"old")
    cari_file.add_file("cert1/device-991/port-1/opr-sc-node.pem", b"old")
    response, errors = cari.sign_request(
        cari_file.to_bytes(), *cari.make_ca(30), days=30
    )

    assert errors == []
    entries = names(response)
    assert "cert1/errors.txt" not in entries
    assert "cert1/issuer/iss-2.pem" not in entries
    assert read(response, "cert1/device-991/port-1/opr-sc-node.pem").startswith(
        b"-----BEGIN CERTIFICATE-----"
    )


def test_install_checks_key_and_issuer(cari, copy, capsys):
    request = cari.make_request(devices(cari, copy, "sc-node.json"))
    ca_certificate, ca_key = cari.make_ca(30)
    response, _ = cari.sign_request(request, ca_certificate, ca_key, days=30)

    # another request replaces the pending key
    cari.make_request(devices(cari, copy, "sc-node.json"))
    assert cari.install_response(response, devices(cari, copy, "sc-node.json")) == []
    assert "is not for this key" in capsys.readouterr().out

    # an issuer that didn't sign the certificate
    request = cari.make_request(devices(cari, copy, "sc-node.json"))
    response, _ = cari.sign_request(request, ca_certificate, ca_key, days=30)
    cari_file = cari.CARIFile.from_bytes(response)
    other, _ = cari.make_ca(30)
    cari_file.files["cert1/issuer/iss-1.pem"] = cari.certificate_pem(other)
    assert (
        cari.install_response(cari_file.to_bytes(), devices(cari, copy, "sc-node.json"))
        == []
    )
    assert "is not signed by an issuer" in capsys.readouterr().out


@pytest.mark.parametrize(
    "entries, message",
    [
        ({"other/device-1/port-1/csr-a.pem": b""}, "is not in the"),
        ({"cert1/": None}, "no device folders"),
        (
            {"cert1/readme.txt": b"", "cert1/device-1/port-1/csr-a.pem": b""},
            "unexpected file",
        ),
        ({"cert1/device-x/port-1/csr-a.pem": b""}, "unexpected folder"),
        ({"cert1/device-4194303/port-1/csr-a.pem": b""}, "out of range"),
        ({"cert1/device-1/router/": None}, "no port folders"),
        ({"cert1/device-1/port-a*b/csr-a.pem": b""}, "unexpected folder"),
        ({"cert1/device-1/port-1/cert-a.pem": b""}, "unexpected file"),
        ({"cert1/device-1/port-1/hub/x": b""}, "unexpected entry"),
        (
            {
                "cert1/device-1/router/hub/": None,
                "cert1/device-1/port-1/csr-a.pem": b"",
            },
            "router folder is not empty",
        ),
        (
            {
                "cert1/request-notes.txt": b"x" * 10241,
                "cert1/device-1/port-1/csr-a.pem": b"",
            },
            "larger than 10 kilobytes",
        ),
    ],
)
def test_invalid_files(cari, entries, message):
    with pytest.raises(cari.CARIError, match=message):
        cari.CARIFile.from_bytes(zip_of(entries)).ports()


def test_sample_certificates_have_identity(cari):
    """make-certs.py gives the sample certificates the same device identity
    that the CARI test CA does (Clause 17.3)."""
    make_certs = load_sample_module("make-certs.py")
    for json_name in cari.SAMPLE_JSON:
        device = cari.Device(os.path.join(SAMPLES, json_name))
        expected = cari.bacnet_uri(device.instance, device.router, device.hub)
        assert make_certs.device_identity(json_name) == expected
        certificate = device.operational_certificate()
        assert cari.identity_uris(certificate) == [expected], json_name
