#!/usr/bin/env python3

"""
BACnet/SC Router Sample
=======================

Runs a BACnet router between a BACnet/SC network and a BACnet/IPv4 network,
built with Application.from_json() from sc-router-1.json (or another file
given with --json).  The device has two network ports:

- network-port,1 is a secure-connect port on network 100, a node that
  connects to the hub function at SC_Primary_Hub_URI,
- network-port,2 is a BACnet/IPv4 port on network 101 (sc-router-1.json) or
  102 (sc-router-2.json), its address is given with --address because it
  depends on the machine, the default 'host' is the address and subnet of
  the machine's default interface.

Run one router on each IPv4 network, both connected to the same hub, and the
two IPv4 networks are joined through the BACnet/SC network:

    python sc-hub.py --binding :4443
    python sc-router.py --json sc-router-1.json --address host \\
        --hub wss://hub.example.org:4443/
    python sc-router.py --json sc-router-2.json --address host \\
        --hub wss://hub.example.org:4443/

or on one machine, with the two IPv4 networks on different UDP ports:

    python sc-router.py --json sc-router-1.json --address host:47808
    python sc-router.py --json sc-router-2.json --address host:47809

Every router on the BACnet/SC network must agree on its network number (100)
and every network must have a unique number, so the IPv4 networks are 101 and
102.  When the hub connection is established the router announces the
networks it can reach with I-Am-Router-To-Network.

The routers have SC_Failover_Hub_URI wss://localhost:4445/, the failover hub
of sc-hub.py --json sc-failover-hub.json.  When the primary hub can't be
reached the hub connector connects to the failover hub, keeps trying the
primary hub, and returns to it when it is back (Clause AB.5.2).  Each time
the router connects to a hub it announces its networks again, so the other
router learns them through whichever hub they are both using.  Use
--failover-hub to give another URI.

The TLS credentials are File objects in the JSON file, the private key is
named by the 'sc_private_key' of the JSON file's "BACpypes" section, relative
to the JSON file, unless --sc-key or BACPYPES_SC_PRIVATE_KEY gives one.  The
certificates and keys in this directory are for testing only, see
make-certs.py to generate new ones.
"""

import asyncio
import os
from typing import Any, Dict, List

from bacpypes3.app import Application
from bacpypes3.argparse import JSONArgumentParser
from bacpypes3.basetypes import SCHubConnectorState
from bacpypes3.debugging import ModuleLogger
from bacpypes3.json import sequence_to_json
from bacpypes3.local.networkport import NetworkPortObject
from bacpypes3.pdu import Address, IPv4Address
from bacpypes3.settings import settings

# some debugging
_debug = 0
_log = ModuleLogger(globals())

HERE = os.path.dirname(os.path.abspath(__file__))

# the properties of a BACnet/IPv4 network port that come from its address
IPV4_ADDRESS_PROPERTIES = (
    "mac-address",
    "ip-address",
    "ip-subnet-mask",
    "bacnet-ip-udp-port",
)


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


def network_port(objects: List[Dict[str, Any]], network_type: str) -> Dict[str, Any]:
    """Return the JSON of the one network port with this network type."""
    ports = [
        obj
        for obj in objects
        if obj["object-identifier"].startswith("network-port,")
        and obj.get("network-type") == network_type
    ]
    if len(ports) != 1:
        raise RuntimeError(f"one {network_type} network port expected")
    return ports[0]


def ipv4_port_address(port: Dict[str, Any], address: str) -> None:
    """Set the address properties of the BACnet/IPv4 network port, as JSON,
    from an address like 'host', 'host:47809' or '192.168.1.10/24'.
    """
    ipv4_address = Address(address)
    if not isinstance(ipv4_address, IPv4Address):
        raise RuntimeError(f"not an IPv4 address: {address}")

    # let a network port object work out the properties, then copy them
    network_port_object = NetworkPortObject(
        ipv4_address,
        objectIdentifier=port["object-identifier"],
        objectName=port["object-name"],
    )
    address_properties = sequence_to_json(network_port_object)
    for property_name in IPV4_ADDRESS_PROPERTIES:
        port[property_name] = address_properties[property_name]


async def main() -> None:
    app = None
    try:
        parser = JSONArgumentParser(description=__doc__.split("\n")[1])
        parser.set_defaults(json=os.path.join(HERE, "sc-router-1.json"))
        parser.add_argument(
            "--address",
            help="BACnet/IPv4 port address, e.g. host:47809 or 192.168.1.10/24,"
            " default from the JSON file or 'host'",
        )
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

        # the per-machine parts of the configuration
        objects = settings.json["application"]
        ipv4_port = network_port(objects, "ipv4")
        if args.address or ("ip-address" not in ipv4_port):
            ipv4_port_address(ipv4_port, args.address or "host")
        sc_port = network_port(objects, "secure-connect")
        if args.hub:
            sc_port["sc-primary-hub-uri"] = args.hub
        if args.failover_hub:
            sc_port["sc-failover-hub-uri"] = args.failover_hub

        app = Application.from_json(objects)
        print(
            f"{app.device_object.objectName} ({app.device_object.objectIdentifier})",
            flush=True,
        )
        for objid, link_layer in app.link_layers.items():
            port_object = app.get_object_id(objid)
            # the address of a secure-connect port is its VMAC
            address = getattr(link_layer, "local_vmac", None) or port_object.address
            print(
                f"    network {port_object.networkNumber}"
                f" {port_object.networkType} at {address}",
                flush=True,
            )

        # find the secure-connect link layer
        sc_link_layer = None
        for link_layer in app.link_layers.values():
            if hasattr(link_layer, "connector"):
                sc_link_layer = link_layer
        if sc_link_layer is None:
            raise RuntimeError("no secure-connect network port")
        connector = sc_link_layer.connector

        # the network numbers of the routers on the other side of the hub are
        # learned from the traffic they forward, so when the hub connection
        # is established tell them which networks are reachable through this
        # router (Clause 6.6.3.3).  That's the primary or the failover hub,
        # the other routers may have just connected to it too.
        async def announce() -> None:
            try:
                await app.nse.i_am_router_to_network()
            except Exception as err:
                _log.warning("I-Am-Router-To-Network: %r", err)

        update_property = connector.on_connector_state_change

        def on_connector_state_change(code, _update=update_property):
            _update(code)
            state = SCHubConnectorState(code)
            if state == SCHubConnectorState.noHubConnection:
                print(f"hub connector: {state}", flush=True)
            else:
                print(f"hub connector: {state} {connector._current_uri()}", flush=True)
            if state != SCHubConnectorState.noHubConnection:
                asyncio.ensure_future(announce())

        connector.on_connector_state_change = on_connector_state_change

        # wait for the IPv4 socket and the hub connection, with a non-zero
        # endpoint retry count this raises an OSError when the socket can't
        # be bound or the hub can't be reached
        try:
            await app.ready()
        except OSError:
            # the reason is already on stderr, one line from bacpypes3
            raise SystemExit(1)

        # route until interrupted
        await asyncio.Future()
    finally:
        if app:
            # BACnet/SC link layers close asynchronously
            for link_layer in app.link_layers.values():
                if hasattr(link_layer, "connector"):
                    await link_layer.close()
                else:
                    link_layer.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
