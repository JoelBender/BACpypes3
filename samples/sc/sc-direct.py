#!/usr/bin/env python3

"""
BACnet/SC Direct Connection Sample
==================================

Runs a BACnet device on a BACnet/SC network whose node switch can make
direct connections to other nodes (Clause AB.4), built with
Application.from_json() from sc-direct-a.json (or another file given with
--json).  Both devices connect to the hub function at SC_Primary_Hub_URI.

- sc-direct-a.json, device 995, accepts direct connections: the node switch
  listens on SC_Direct_Connect_Binding (localhost:4444) and answers an
  Address-Resolution with its SC_Direct_Connect_Accept_URIs
  (wss://localhost:4444/),
- sc-direct-b.json, device 996, initiates direct connections: with --peer it
  finds the peer device with Who-Is, reads its name through the hub, asks the
  peer for its URIs with Address-Resolution, connects to it directly, then
  reads its name again through the direct connection.

Run the hub and the two devices in three terminals:

    python sc-hub.py
    python sc-direct.py
    python sc-direct.py --json sc-direct-b.json --peer 995

Once the direct connection is up, unicast messages between the two devices
go through it, broadcasts still go through the hub.  The direct connection
is not reconnected if it closes, messages go through the hub again.

To run the devices on different machines, give the accepting device a
binding on every interface and a URI the other machine can reach:

    python sc-direct.py --hub wss://<hub host>:4443/ \\
        --binding :4444 --accept-uri wss://<this host>:4444/

The TLS credentials are File objects in the JSON file, the private key is
named by the 'sc_private_key' of the JSON file's "BACpypes" section, relative
to the JSON file, unless --sc-key or BACPYPES_SC_PRIVATE_KEY gives one.  The
certificates and keys in this directory are for testing only, see
make-certs.py to generate new ones.
"""

import asyncio
import os
from typing import Any, List, Optional

from bacpypes3.app import Application
from bacpypes3.argparse import JSONArgumentParser
from bacpypes3.debugging import ModuleLogger
from bacpypes3.pdu import SecureConnectAddress
from bacpypes3.primitivedata import ObjectIdentifier
from bacpypes3.settings import settings

# some debugging
_debug = 0
_log = ModuleLogger(globals())

HERE = os.path.dirname(os.path.abspath(__file__))


def private_key_setting(json_path: str) -> None:
    """Use the private key named in the JSON file's "BACpypes" section,
    relative to the JSON file, unless one was given on the command line or in
    the environment."""
    if settings.sc_private_key:
        return
    private_key = settings.json.get("BACpypes", {}).get("sc_private_key")
    if private_key:
        settings.sc_private_key = os.path.join(
            os.path.dirname(os.path.abspath(json_path)), private_key
        )


def connection_status(entries: List[Any]) -> None:
    """Print SC_Direct_Connect_Connection_Status (Clause 12.56.64)."""
    print("direct connections:", flush=True)
    if not entries:
        print("    none", flush=True)
    for entry in entries:
        # an accepted connection has no URI
        uri = entry.uri or "(accepted)"
        peer_vmac = entry.peerVMAC.hex() if entry.peerVMAC else "?"
        line = f"    {uri} {entry.connectionState} peer {peer_vmac}"
        if entry.error is not None:
            line += f" {entry.error.errorCode}: {entry.errorDetails}"
        print(line, flush=True)


async def direct_to_peer(app: Application, switch: Any, instance: int) -> None:
    """Find the peer device, read its name through the hub, connect to it
    directly and read its name again through the direct connection."""
    i_ams = await app.who_is(instance, instance)
    if not i_ams:
        print(f"device {instance} not found", flush=True)
        return
    address = i_ams[0].pduSource
    if address.addrNet:
        # direct connections are between nodes of the same BACnet/SC network
        print(f"device {instance} is on another network: {address}", flush=True)
        return
    device_identifier = ObjectIdentifier(("device", instance))
    vmac = SecureConnectAddress(address.addrAddr)

    object_name = await app.read_property(address, device_identifier, "object-name")
    print(f"through the hub: {device_identifier} {object_name!r}", flush=True)

    # Address-Resolution through the hub (Clause AB.4.1)
    try:
        uris = await switch.resolve(vmac)
        print(f"{vmac} accepts direct connections at {uris}", flush=True)
    except RuntimeError as err:
        # a NAK if the peer doesn't accept direct connections
        print(f"{vmac} {err}", flush=True)
        return
    except asyncio.TimeoutError:
        print(f"{vmac} address resolution failed: no answer", flush=True)
        return

    if not await switch.connect(vmac, uris):
        print(f"direct connection to {vmac} failed", flush=True)
        return
    print(f"direct connection to {vmac} established", flush=True)

    object_name = await app.read_property(address, device_identifier, "object-name")
    print(f"direct: {device_identifier} {object_name!r}", flush=True)


async def main() -> None:
    app = None
    try:
        parser = JSONArgumentParser(description=__doc__.split("\n")[1])
        parser.set_defaults(json=os.path.join(HERE, "sc-direct-a.json"))
        parser.add_argument(
            "--hub",
            help="primary hub URI, e.g. wss://hub.example.org:4443/, default"
            " from the JSON file",
        )
        parser.add_argument(
            "--binding",
            help="direct connect binding, e.g. ':4444' for every interface,"
            " default from the JSON file",
        )
        parser.add_argument(
            "--accept-uri",
            action="append",
            help="URI where this device accepts direct connections, may be"
            " repeated, default from the JSON file",
        )
        parser.add_argument(
            "--peer",
            type=int,
            help="device instance to connect to directly",
        )
        args = parser.parse_args()
        private_key_setting(args.json)

        objects = settings.json["application"]
        for obj in objects:
            if obj.get("network-type") != "secure-connect":
                continue
            if args.hub:
                obj["sc-primary-hub-uri"] = args.hub
            if args.binding:
                obj["sc-direct-connect-binding"] = args.binding
            if args.accept_uri:
                obj["sc-direct-connect-accept-uris"] = args.accept_uri

        app = Application.from_json(objects)
        print(
            f"{app.device_object.objectName} ({app.device_object.objectIdentifier})",
            flush=True,
        )

        link_layer = next(iter(app.link_layers.values()))
        switch: Optional[Any] = link_layer.switch
        if switch is None:
            raise RuntimeError("the network port does not support direct connections")
        if switch.accept_enabled:
            print(f"accepts direct connections at {switch.accept_uris}", flush=True)
        if switch.initiate_enabled:
            print("initiates direct connections", flush=True)

        # the application keeps the network port properties up to date, print
        # the status as well
        update_properties = switch.on_status_change

        def on_status_change(status, failed_requests, _update=update_properties):
            _update(status, failed_requests)
            connection_status(status)

        switch.on_status_change = on_status_change

        # wait for the listening socket and the hub connection, with a
        # non-zero endpoint retry count this raises an OSError when the
        # socket can't be bound or the hub can't be reached
        print(f"connecting to {link_layer.connector._current_uri()}", flush=True)
        try:
            await app.ready()
        except OSError:
            # the reason is already on stderr, one line from bacpypes3
            raise SystemExit(1)
        print(f"connected as {link_layer.local_vmac}", flush=True)

        if args.peer is not None:
            if not switch.initiate_enabled:
                raise RuntimeError("this device does not initiate direct connections")
            await direct_to_peer(app, switch, args.peer)

        # stay on the network
        await asyncio.Future()
    finally:
        if app:
            # BACnet/SC link layers close asynchronously
            for link_layer in app.link_layers.values():
                await link_layer.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
