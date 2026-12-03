#!/usr/bin/env python3

"""
BACnet/SC Hub Sample
====================

Runs a BACnet device whose secure-connect network port performs the BACnet/SC
hub function, built with Application.from_json() from sc-hub.json:

- the hub function accepts hub connections on the SC_Hub_Function_Binding
  (localhost:4443) and forwards BVLC messages between the connected nodes,
- the device's own node connects to its hub function in the same manner as
  any other node, using SC_Primary_Hub_URI (wss://localhost:4443/).

The TLS credentials are File objects in the JSON file: the network port's
Operational_Certificate_File and Issuer_Certificate_Files refer to them.  The
private key is not a BACnet object, the 'sc_private_key' of the JSON file's
"BACpypes" section names it, relative to the JSON file, unless --sc-key or the
BACPYPES_SC_PRIVATE_KEY environment variable gives one.

Run the hub in one terminal and the node in another:

    python sc-hub.py
    python sc-node.py

To accept connections from other machines, bind to every interface with
--binding :4443 and give the other devices --hub wss://<this host>:4443/.

The certificates and keys in this directory are for testing only, see
make-certs.py to generate new ones.
"""

import asyncio
import ipaddress
import os
from typing import List

from bacpypes3.app import Application
from bacpypes3.argparse import JSONArgumentParser
from bacpypes3.basetypes import SCFailedConnectionRequest, SCHubFunctionConnection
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


def show_status(
    connections: List[SCHubFunctionConnection],
    failed_requests: List[SCFailedConnectionRequest],
) -> None:
    """Print the hub connections and the failed connection requests."""
    print("hub connections:", flush=True)
    for connection in connections:
        peer_address = connection.peerAddress
        host = ipaddress.ip_address(bytes(peer_address.host.ipAddress))
        print(
            f"    {connection.peerVMAC.hex()}  {connection.connectionState}"
            f"  {host} port {peer_address.port}",
            flush=True,
        )
    for request in failed_requests:
        print(
            f"    failed: {request.error.errorCode}  {request.errorDetails or ''}",
            flush=True,
        )


async def main() -> None:
    app = None
    try:
        parser = JSONArgumentParser(description=__doc__.split("\n")[1])
        parser.set_defaults(json=os.path.join(HERE, "sc-hub.json"))
        parser.add_argument(
            "--binding",
            help="hub function binding, e.g. ':4443' for every interface,"
            " default from the JSON file",
        )
        args = parser.parse_args()
        private_key_setting(args.json)

        # the hub function only accepts connections on its binding, which is
        # localhost in the JSON file
        objects = settings.json["application"]
        if args.binding:
            for obj in objects:
                if obj.get("sc-hub-function-enable"):
                    obj["sc-hub-function-binding"] = args.binding

        app = Application.from_json(objects)
        print(
            f"{app.device_object.objectName} ({app.device_object.objectIdentifier})",
            flush=True,
        )

        # show the connections as they come and go, the application keeps
        # the network port properties up to date
        for objid, link_layer in app.link_layers.items():
            hub_function = getattr(link_layer, "hub_function", None)
            if hub_function is None:
                continue
            network_port = app.get_object_id(objid)
            print(f"hub function on {network_port.scHubFunctionBinding}", flush=True)

            update_properties = hub_function.on_status_change

            def on_status_change(
                connections, failed_requests, _update=update_properties
            ):
                _update(connections, failed_requests)
                show_status(connections, failed_requests)

            hub_function.on_status_change = on_status_change

        await asyncio.Future()
    finally:
        if app:
            # BACnet/SC link layers close asynchronously: the local node
            # disconnects, then the hub function disconnects the other nodes
            for link_layer in app.link_layers.values():
                await link_layer.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
