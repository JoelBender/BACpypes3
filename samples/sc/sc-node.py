#!/usr/bin/env python3

"""
BACnet/SC Node Sample
=====================

Runs a BACnet device on a BACnet/SC network, built with
Application.from_json() from sc-node.json.  Its secure-connect network port
connects to the hub function at SC_Primary_Hub_URI (wss://localhost:4443/),
then the device looks for the other devices on the network with Who-Is and
reads the name of each one it finds.

The TLS credentials are File objects in the JSON file: the network port's
Operational_Certificate_File and Issuer_Certificate_Files refer to them.  The
private key is not a BACnet object, the 'sc_private_key' of the JSON file's
"BACpypes" section names it, relative to the JSON file, unless --sc-key or the
BACPYPES_SC_PRIVATE_KEY environment variable gives one.

Run the hub in one terminal and the node in another:

    python sc-hub.py
    python sc-node.py

To connect to a hub on another machine use --hub wss://<hub host>:4443/.
The failover hub is wss://localhost:4445/ (sc-hub.py --json
sc-failover-hub.json), use --failover-hub to give another one.

The certificates and keys in this directory are for testing only, see
make-certs.py to generate new ones.
"""

import asyncio
import os

from bacpypes3.apdu import ErrorRejectAbortNack
from bacpypes3.app import Application
from bacpypes3.argparse import JSONArgumentParser
from bacpypes3.debugging import ModuleLogger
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


async def main() -> None:
    app = None
    try:
        parser = JSONArgumentParser(description=__doc__.split("\n")[1])
        parser.set_defaults(json=os.path.join(HERE, "sc-node.json"))
        parser.add_argument(
            "--hub",
            help="primary hub URI, e.g. wss://hub.example.org:4443/, default"
            " from the JSON file",
        )
        parser.add_argument(
            "--failover-hub",
            help="failover hub URI, e.g. wss://failover.example.org:4445/,"
            " default from the JSON file",
        )
        args = parser.parse_args()
        private_key_setting(args.json)

        objects = settings.json["application"]
        for obj in objects:
            if obj.get("network-type") != "secure-connect":
                continue
            if args.hub:
                obj["sc-primary-hub-uri"] = args.hub
            if args.failover_hub:
                obj["sc-failover-hub-uri"] = args.failover_hub

        app = Application.from_json(objects)
        print(
            f"{app.device_object.objectName} ({app.device_object.objectIdentifier})",
            flush=True,
        )

        # wait for the hub connection, with a non-zero endpoint retry count
        # this raises a ConnectionError when the hub can't be reached
        link_layer = next(iter(app.link_layers.values()))
        print(f"connecting to {link_layer.connector._current_uri()}", flush=True)
        try:
            await app.ready()
        except OSError:
            # the reason is already on stderr, one line from bacpypes3
            raise SystemExit(1)
        print(
            f"connected to {link_layer.connector._current_uri()}"
            f" as {link_layer.local_vmac}",
            flush=True,
        )

        # look for the other devices and read their names
        found = 0
        for i_am in await app.who_is():
            device_identifier = i_am.iAmDeviceIdentifier
            if device_identifier == app.device_object.objectIdentifier:
                continue
            found += 1
            try:
                object_name = await app.read_property(
                    i_am.pduSource, device_identifier, "object-name"
                )
                description = repr(object_name)
            except ErrorRejectAbortNack as err:
                # e.g. no-response while the node is switching hubs
                description = f"({err})"
            print(
                f"    {device_identifier} {description} at {i_am.pduSource}",
                flush=True,
            )
        if not found:
            print("    no other devices found", flush=True)

        # stay on the network, the hub connection is maintained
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
