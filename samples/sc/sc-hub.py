#!/usr/bin/env python3

"""
BACnet/SC Hub Sample
====================

Runs a BACnet device whose secure-connect network port performs the BACnet/SC
hub function, built with Application.from_json() from sc-hub.json (or another
file given with --json):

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

A failover hub is a second hub device, sc-failover-hub.json (device 997),
whose hub function is on localhost:4445.  Its own node connects to the primary
hub like every other node, and uses its own hub function as its failover hub:

    python sc-hub.py
    python sc-hub.py --json sc-failover-hub.json

The other devices have SC_Failover_Hub_URI wss://localhost:4445/, so when the
primary hub stops they connect to the failover hub, and when it is back they
return to it (Clause AB.5.2).  On different machines give the failover hub
--binding :4445 --hub wss://<primary host>:4443/ --failover-hub
wss://<this host>:4445/.

The certificates and keys in this directory are for testing only, see
make-certs.py to generate new ones.
"""

import asyncio
import ipaddress
import os
from typing import List

from bacpypes3.app import Application
from bacpypes3.argparse import JSONArgumentParser
from bacpypes3.basetypes import (
    SCFailedConnectionRequest,
    SCHubConnectorState,
    SCHubFunctionConnection,
)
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
        parser.add_argument(
            "--hub",
            help="primary hub URI of this device's node, default from the JSON file",
        )
        parser.add_argument(
            "--failover-hub",
            help="failover hub URI of this device's node, default from the JSON file",
        )
        args = parser.parse_args()
        private_key_setting(args.json)

        # the hub function only accepts connections on its binding, which is
        # localhost in the JSON file
        objects = settings.json["application"]
        for obj in objects:
            if not obj.get("sc-hub-function-enable"):
                continue
            if args.binding:
                obj["sc-hub-function-binding"] = args.binding
            if args.hub:
                obj["sc-primary-hub-uri"] = args.hub
            if args.failover_hub:
                obj["sc-failover-hub-uri"] = args.failover_hub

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

            # this device's node is a node like any other, it can be on the
            # primary or the failover hub
            connector = link_layer.connector
            update_state = connector.on_connector_state_change

            def on_connector_state_change(
                code, _update=update_state, _connector=connector
            ):
                _update(code)
                state = SCHubConnectorState(code)
                if state == SCHubConnectorState.noHubConnection:
                    print(f"hub connector: {state}", flush=True)
                else:
                    print(
                        f"hub connector: {state} {_connector._current_uri()}",
                        flush=True,
                    )

            connector.on_connector_state_change = on_connector_state_change

        # wait for the hub function to be listening and this device's node to
        # be connected, with a non-zero endpoint retry count this raises an
        # OSError when the port can't be bound
        try:
            await app.ready()
        except OSError:
            # the reason is already on stderr, one line from bacpypes3
            raise SystemExit(1)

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
