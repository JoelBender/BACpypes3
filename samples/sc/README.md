# BACnet/SC Samples

These samples build a small BACnet Secure Connect (BACnet/SC, Annex AB)
internetwork from JSON files with `Application.from_json()`:

- **sc-hub.py**: a device whose network port also performs the *hub function*.
  It accepts the hub connections of every node and forwards messages between
  them.
- **sc-node.py**: a device that connects to the hub, looks for the other
  devices with Who-Is, and reads their names.
- **sc-router.py**: a BACnet router with two network ports. One is a node
  connected to the hub, the other is on a BACnet/IPv4 network. Run one router
  on each of two IPv4 networks and the networks are joined through the
  BACnet/SC network.

```
   BACnet/IPv4 network 101         BACnet/SC network 100          BACnet/IPv4 network 102
                                   +--------------------+
   devices --+                     |  sc-hub.py  (990)  |                    +-- devices
             |                     |  hub function      |                    |
   +---------+--------+    wss     |      ^             |    wss    +--------+---------+
   | sc-router.py     |----------->|      | wss         |<----------| sc-router.py     |
   | sc-router-1.json |            |  local node        |           | sc-router-2.json |
   | (992)            |            +--------------------+           | (993)            |
   +------------------+                   ^                         +------------------+
                                          | wss
                                   +------+-------+
                                   | sc-node.py   |
                                   | (991)        |
                                   +--------------+
```

On BACnet/SC there are no direct connections between the nodes. Every node,
including the hub device's own node, opens a TLS-secured WebSocket to the hub
function, and the hub function forwards each message to its destination VMAC,
or to every other node for a broadcast.

## The files

| File | Used by | Contents |
|---|---|---|
| `sc-hub.json` | `sc-hub.py` | device,990 and a secure-connect port with the hub function enabled |
| `sc-node.json` | `sc-node.py` | device,991 and a secure-connect port |
| `sc-router-1.json` | `sc-router.py` (default) | device,992, a secure-connect port on network 100 and an IPv4 port on network 101 |
| `sc-router-2.json` | `sc-router.py --json sc-router-2.json` | device,993, the same with the IPv4 port on network 102 |
| `ca.pem` | every device | the signing CA, the issuer certificate of every operational certificate |
| `hub.pem`, `hub-key.pem` | `sc-hub.json` | the hub device's operational certificate and private key |
| `node.pem`, `node-key.pem` | `sc-node.json` | the node device's operational certificate and private key |
| `router-1.pem`, `router-1-key.pem` | `sc-router-1.json` | the first router's certificate and key |
| `router-2.pem`, `router-2-key.pem` | `sc-router-2.json` | the second router's certificate and key |
| `make-certs.py` | | generates all of the PEM files and copies the certificates into the JSON files |

### How a JSON file describes a device

Each JSON file has an `"application"` list with the objects of one device, and
`Application.from_json()` builds the device and its protocol stack from it:

- The **device object** has the `device-uuid`. Every BACnet/SC device needs one,
  and it has to stay the same across restarts.
- A **network port** with `"network-type": "secure-connect"` becomes an
  `SCNodeLinkLayer` that connects to `sc-primary-hub-uri`. Its `mac-address`
  is the node's VMAC. Its `operational-certificate-file` and
  `issuer-certificate-files` refer to File objects in the same device:

  ```json
  "operational-certificate-file": "file,1",
  "issuer-certificate-files": ["file,2", "file,3"],
  "certificate-signing-request-file": "file,4"
  ```

- The **File objects** hold the PEM text in a `"file-data"` list of lines. In
  these samples file,1 is the device's certificate, file,2 is `ca.pem`, and
  file,3 (the second issuer) and file,4 (a certificate signing request) are
  empty.
- In `sc-hub.json` the port also has `sc-hub-function-enable`,
  `sc-hub-function-binding` (where the hub function listens, `localhost:4443`)
  and `sc-hub-function-accept-uris`. That gives the port an `SCHubFunction`,
  which starts before the port's own node connects to it at
  `wss://localhost:4443/`, the same as any other node.
- A router has a second network port, `"network-type": "ipv4"`, and both of its
  ports have a configured `network-number`.

The private key is not a BACnet object. Each JSON file's `"BACpypes"` section
names it, relative to the JSON file:

```json
"BACpypes": {"color": false, "sc_private_key": "node-key.pem"}
```

The applications read that name themselves. `--sc-key` or the
`BACPYPES_SC_PRIVATE_KEY` environment variable takes precedence.

### Addresses and network numbers

| Device | Instance | VMAC | Networks |
|---|---|---|---|
| SC-Hub | 990 | `02a0b0c0d0e0` | 100 (not configured) |
| SC-Node | 991 | `12c96f460a7e` | 100 (not configured) |
| SC-Router-1 | 992 | `524eb1cc9092` | 100, 101 |
| SC-Router-2 | 993 | `32b478429342` | 100, 102 |

Only the routers need to know network numbers. Every router on the BACnet/SC
network has to use the same number for it (100), and every network in the
internetwork needs its own number, so the two IPv4 networks are 101 and 102.

### Certificates

The PEM files are for **testing only**. The private keys are in the
repository and are not protected. To replace them, run:

```bash
python make-certs.py            # needs the 'cryptography' package
```

This generates a new CA and a new certificate and key for every device, all
directly signed by the CA (Clause AB.7.4.1), and copies the certificates into
the File objects of each JSON file. The CA's private key is not kept, so every
run replaces every certificate. TLS host name checking is off (the devices
authenticate each other with their certificates and the CA), so the same
certificates work wherever the hub runs.

## Running the samples

Run everything from this directory, in a separate terminal for each
application, and stop each one with Ctrl-C. Each one disconnects from the hub
when it stops, and when the hub stops it disconnects the remaining nodes.

### A hub and a node

```bash
python sc-hub.py
python sc-node.py
```

The hub prints its connection list every time it changes, starting with its
own node:

```
SC-Hub (device,990)
hub function on localhost:4443
hub connections:
    02a0b0c0d0e0  connected  127.0.0.1 port 50096
hub connections:
    02a0b0c0d0e0  connected  127.0.0.1 port 50096
    12c96f460a7e  connected  127.0.0.1 port 50108
```

The node finds the hub device:

```
SC-Node (device,991)
connecting to wss://localhost:4443/
connected as 0x12c96f460a7e
    device,990 'SC-Hub' at 0x02a0b0c0d0e0
```

When the node stops with Ctrl-C its entry becomes `not-connected`. If the
process is killed instead, the entry becomes `disconnected-with-errors`.

### Routers between two IPv4 networks

The hub only listens on `localhost`. To accept connections from other
machines, bind it to every interface:

```bash
python sc-hub.py --binding :4443
```

Then on a machine on the first IPv4 network:

```bash
python sc-router.py --json sc-router-1.json --address host \
    --hub wss://hub.example.org:4443/
```

and on a machine on the second IPv4 network:

```bash
python sc-router.py --json sc-router-2.json --address host \
    --hub wss://hub.example.org:4443/
```

`--address` is the address of the router's BACnet/IPv4 port. `host` (the
default) is the address and subnet of the machine's default interface, so the
same command works on any machine. Add a UDP port with `host:47809`, or give an
address and prefix length, such as `192.168.1.10/24`, to use another
interface. `--hub` overrides `sc-primary-hub-uri`. `sc-node.py` takes `--hub`
too.

The router prints its ports; here `host` is 192.168.1.10:

```
SC-Router-1 (device,992)
    network 100 secure-connect at 0x524eb1cc9092
    network 101 ipv4 at 192.168.1.10
hub connector: connected-to-primary
```

When its hub connection comes up, a router sends I-Am-Router-To-Network on each
of its ports (Clause 6.6.3.3), so the other router learns which networks are
reached through it. A Who-Is from a device on network 101 then reaches the
devices on network 102, the hub and the node, and their I-Am messages come
back through both routers.

**On one machine.** A BACnet/IP network is a broadcast domain *and* a UDP
port, so one machine can be on both IPv4 networks by using two UDP ports:

```bash
python sc-hub.py
python sc-router.py --json sc-router-1.json --address host:47808
python sc-router.py --json sc-router-2.json --address host:47809
python sc-node.py
```

The node's Who-Is now goes out through both routers, and the devices on your
LAN that use UDP port 47808 answer as devices on network 101:

```
    device,990 'SC-Hub' at 0x02a0b0c0d0e0
    device,992 'SC-Router-1' at 0x524eb1cc9092
    device,993 'SC-Router-2' at 0x32b478429342
    device,1234 'LAN-Device' at 101:192.168.1.20
```

In this arrangement no other BACnet/IP application on the same machine can use
those two UDP ports, so the devices on the IPv4 networks have to be on other
machines. Loopback addresses don't work as a substitute: a BACnet/IPv4 port
treats every `127.x.x.x` address on its own UDP port as itself, so two
applications on `127.0.0.11` and `127.0.0.12` can't reach each other.

### An interactive shell on the BACnet/SC network

The bacpypes3 shell can also be a node, with its credentials given as files.
Use a VMAC and device instance that no other device uses:

```bash
python -m bacpypes3 --instance 994 --name SC-Shell \
    --sc-hub wss://localhost:4443/ --sc-vmac 0x42c0ffee0001 \
    --sc-uuid 6f1f3c8e-6b2d-4a59-9a43-3e0a2b7c5d10 \
    --sc-cert node.pem --sc-key node-key.pem --sc-ca ca.pem
```

```
> whois *:*
990 0x02a0b0c0d0e0
992 0x524eb1cc9092
993 0x32b478429342
1234 101:192.168.1.20
> read 101:192.168.1.20 device,1234 object-name
LAN-Device
> wirtn
0x524eb1cc9092
    101
0x32b478429342
    102
```

Use `*:*` (a global broadcast) to reach other networks. `*` is a local
broadcast, which stays on the BACnet/SC network.

## Watching packets move through the stack

Every layer of the stack is a separate object with its own logger, and
`--debug` followed by logger names turns those loggers on. A message going
down the stack shows up as an `indication` at each layer, and a message coming
up shows up as a `confirmation`. Each line is followed by the contents of the
PDU at that point, so you can see each layer add its header on the way down
and remove it on the way up.

The layers of a BACnet/SC node, top to bottom:

| Layer | Object | Logger |
|---|---|---|
| Application | `Application` | `bacpypes3.app.Application` |
| Application service | `ApplicationServiceAccessPoint` | `bacpypes3.appservice.ApplicationServiceAccessPoint` |
| Network | `NetworkServiceAccessPoint`, a `NetworkAdapter` per port | `bacpypes3.netservice.NetworkServiceAccessPoint` |
| BVLC service | `SCNodeLinkLayer` (an `SCBVLLServiceAccessPoint`) | `bacpypes3.sc.service.SCBVLLServiceAccessPoint` |
| BVLC encoding | `BVLLCodec` | `bacpypes3.sc.bvll.BVLLCodec` |
| Hub connection | `SCHubConnector` (the WebSocket) | `bacpypes3.sc.service.SCHubConnector` |

The hub function is not in the stack. It is a WebSocket server next to it,
with one `HubConnection` per node:

| Object | Logger |
|---|---|
| `SCHubFunction` | `bacpypes3.sc.hub.SCHubFunction` |
| `HubConnection` | `bacpypes3.sc.hub.HubConnection` |

A router's BACnet/IPv4 port, top to bottom below the network layer:

| Layer | Object | Logger |
|---|---|---|
| BVLL service | `NormalLinkLayer` (a `BIPNormal`) | `bacpypes3.ipv4.service.BIPNormal` |
| BVLL encoding | `BVLLCodec` | `bacpypes3.ipv4.bvll.BVLLCodec` |
| Annex J multiplexer | `UDPMultiplexer` | `bacpypes3.ipv4.service.UDPMultiplexer` |
| UDP | `IPv4DatagramServer` | `bacpypes3.ipv4.IPv4DatagramServer` |

Some tips:

- `--loggers` lists every logger name.
- Debugging output goes to stderr, so `2> node-debug.log` captures it.
  `--debug bacpypes3.netservice.NetworkServiceAccessPoint:net.log` sends one
  logger's output to its own file.
- `--color` gives each logger its own color, which makes the layers easier to
  tell apart.
- The output is long. The examples below are trimmed to the lines that show
  each step, and the `0x...` object addresses will differ.

### A Who-Is leaving the node

With the hub running, run the node with every layer of its stack turned on:

```bash
python sc-node.py --debug \
    bacpypes3.appservice.ApplicationServiceAccessPoint \
    bacpypes3.netservice.NetworkServiceAccessPoint \
    bacpypes3.sc.service.SCBVLLServiceAccessPoint \
    bacpypes3.sc.bvll.BVLLCodec \
    bacpypes3.sc.service.SCHubConnector
```

The application service layer encodes the Who-Is request as an APDU, `10 08`
(Unconfirmed-Request, Who-Is):

```
DEBUG:bacpypes3.appservice.ApplicationServiceAccessPoint:sap_indication <bacpypes3.apdu.WhoIsRequest(UnconfirmedRequestPDU) ...>
        pduDestination = <GlobalBroadcast *:*>
DEBUG:bacpypes3.appservice.ApplicationServiceAccessPoint:    - pdu: <bacpypes3.pdu.PDU object at ...>
        pduDestination = <GlobalBroadcast *:*>
        pduData = x'10.08'
```

The network layer turns the global broadcast into a local broadcast on the
port, with a DNET of X'FFFF' in the NPDU header. `01 20 ff ff 00 ff` is
version 1, the DNET-present control bit, DNET X'FFFF', DLEN 0 and a hop count
of 255:

```
DEBUG:bacpypes3.netservice.NetworkServiceAccessPoint:indication <bacpypes3.pdu.PDU object at ...>
        pduDestination = <GlobalBroadcast *:*>
        pduData = x'10.08'
DEBUG:bacpypes3.sc.service.SCBVLLServiceAccessPoint:indication <bacpypes3.pdu.PDU object at ...>
        pduDestination = <LocalBroadcast *>
        pduData = x'01.20.ff.ff.00.ff.10.08'
```

The BVLC service makes an Encapsulated-NPDU for the broadcast VMAC, and the
codec encodes it. `01 04 00 01 ff ff ff ff ff ff` is the function
(Encapsulated-NPDU), the control flags (destination VMAC present), the Message
ID and the destination VMAC. These are the octets of the WebSocket message:

```
DEBUG:bacpypes3.sc.service.SCBVLLServiceAccessPoint:    - lpdu: <bacpypes3.sc.bvll.EncapsulatedNPDU object at ...>
        bvlcFunction = 1
        bvlcMessageID = 1
        bvlcDestinationVirtualAddress = <SecureConnectAddress 0xffffffffffff>
        pduData = x'01.20.ff.ff.00.ff.10.08'
DEBUG:bacpypes3.sc.bvll.BVLLCodec:    - pdu: <bacpypes3.pdu.PDU object at ...>
        pduData = x'01.04.00.01.ff.ff.ff.ff.ff.ff.01.20.ff.ff.00.ff.10.08'
DEBUG:bacpypes3.sc.service.SCHubConnector:indication <bacpypes3.pdu.PDU object at ...>
        pduData = x'01.04.00.01.ff.ff.ff.ff.ff.ff.01.20.ff.ff.00.ff.10.08'
```

The hub device's I-Am comes back up through the same layers. The hub function
replaced the destination VMAC with the *originating* VMAC (control flags
X'08'), so the BVLC service knows who sent it:

```
DEBUG:bacpypes3.sc.service.SCHubConnector:_fsm_message <bacpypes3.sc.bvll.EncapsulatedNPDU object at ...>
        bvlcControlFlags = 8
        bvlcOriginatingVirtualAddress = <VirtualAddress 0x02a0b0c0d0e0>
DEBUG:bacpypes3.sc.bvll.BVLLCodec:confirmation <bacpypes3.pdu.PDU object at ...>
        pduData = x'01.08.00.01.02.a0.b0.c0.d0.e0.01.00.10.00.c4.02.00.03.de.22...'
DEBUG:bacpypes3.sc.service.SCBVLLServiceAccessPoint:    - pdu: <bacpypes3.pdu.PDU object at ...>
        pduSource = <SecureConnectAddress 0x02a0b0c0d0e0>
        pduDestination = <SecureConnectAddress 0x12c96f460a7e>
        pduData = x'01.00.10.00.c4.02.00.03.de.22.05.c4.91.00.22.03.e7'
DEBUG:bacpypes3.netservice.NetworkServiceAccessPoint:    - no DADR
DEBUG:bacpypes3.netservice.NetworkServiceAccessPoint:    - processing PDU locally
DEBUG:bacpypes3.appservice.ApplicationServiceAccessPoint:    - apdu: <bacpypes3.apdu.IAmRequest(UnconfirmedRequestPDU) ...>
```

### The hub function forwarding

```bash
python sc-hub.py --debug bacpypes3.sc.hub.SCHubFunction bacpypes3.sc.hub.HubConnection
```

`HubConnection` shows each node's Connect-Request and Disconnect-Request.
`SCHubFunction` shows each forwarded message. A broadcast goes to every
connection except the one it came from, and a unicast goes to one:

```
DEBUG:bacpypes3.sc.hub.HubConnection:message <HubConnection ? awaiting-request> <bacpypes3.sc.bvll.ConnectRequest object at ...>
DEBUG:bacpypes3.sc.hub.SCHubFunction:_connect_request 12c96f460a7e 3af64b3d-d37a-47c2-ac2f-337dfbeecdb6
DEBUG:bacpypes3.sc.hub.SCHubFunction:    - broadcast from 12c96f460a7e to 3
DEBUG:bacpypes3.sc.hub.SCHubFunction:    - unicast from 02a0b0c0d0e0 to 12c96f460a7e
DEBUG:bacpypes3.sc.hub.SCHubFunction:    - unicast from 32b478429342 to 12c96f460a7e
DEBUG:bacpypes3.sc.hub.SCHubFunction:    - unicast from 524eb1cc9092 to 12c96f460a7e
```

That's the node's Who-Is going to the hub's node and both routers, then their
I-Am messages coming back.

### A router between BACnet/SC and BACnet/IP

```bash
python sc-router.py --json sc-router-1.json --address host --debug \
    bacpypes3.netservice.NetworkServiceAccessPoint \
    bacpypes3.sc.service.SCBVLLServiceAccessPoint \
    bacpypes3.ipv4.service.BIPNormal \
    bacpypes3.ipv4.IPv4DatagramServer
```

When router-2 connects, its I-Am-Router-To-Network arrives on the BACnet/SC
port, and router-1 records that network 102 is reached through router-2's
VMAC:

```
DEBUG:bacpypes3.netservice.NetworkServiceAccessPoint:    - network layer message
DEBUG:bacpypes3.netservice.NetworkServiceAccessPoint:update_router_references 100 <SecureConnectAddress 0x32b478429342> [102]
```

The node's Who-Is comes up from the BACnet/SC port. It has a DADR of
`*:*`, so the router processes it locally (its own device answers) and also
forwards it:

```
DEBUG:bacpypes3.sc.service.SCBVLLServiceAccessPoint:    - pdu: <bacpypes3.pdu.PDU object at ...>
        pduSource = <SecureConnectAddress 0x12c96f460a7e>
        pduDestination = <LocalBroadcast *>
        pduData = x'01.20.ff.ff.00.ff.10.08'
DEBUG:bacpypes3.netservice.NetworkServiceAccessPoint:    - DADR is global broadcast
DEBUG:bacpypes3.netservice.NetworkServiceAccessPoint:    - processLocally: True
DEBUG:bacpypes3.netservice.NetworkServiceAccessPoint:    - forwardMessage: True
```

On the way down the IPv4 port, the network layer adds the source network and
address (SNET 100, SADR the node's VMAC) and decrements the hop count.
`01 28 ff ff 00 00 64 06 12 c9 6f 46 0a 7e fe` is version 1, DNET and SNET
present, DNET X'FFFF', DLEN 0, SNET 100, SLEN 6, the node's VMAC and a hop
count of 254. The BVLL service wraps it in an Original-Broadcast-NPDU
(`81 0b`), and it goes out as a UDP broadcast:

```
DEBUG:bacpypes3.ipv4.service.BIPNormal:indication <bacpypes3.pdu.PDU object at ...>
        pduDestination = <LocalBroadcast *>
        pduData = x'01.28.ff.ff.00.00.64.06.12.c9.6f.46.0a.7e.fe.10.08'
DEBUG:bacpypes3.ipv4.service.BIPNormal:    - lpdu: <bacpypes3.ipv4.bvll.OriginalBroadcastNPDU object at ...>
DEBUG:bacpypes3.ipv4.IPv4DatagramServer:indication <bacpypes3.pdu.PDU object at ...>
        pduData = x'81.0b.00.15.01.28.ff.ff.00.00.64.06.12.c9.6f.46.0a.7e.fe.10...'
DEBUG:bacpypes3.ipv4.IPv4DatagramServer:    - pdu_destination: ('192.168.1.255', 47808)
```

A device on the IPv4 network answers with an I-Am addressed to the node, DADR
`100:0x12c96f460a7e`. The router finds network 100 directly connected, adds
SNET 101 and the device's address as the SADR, and sends it to the node's VMAC
through the hub:

```
DEBUG:bacpypes3.netservice.NetworkServiceAccessPoint:process_npdu <bacpypes3.netservice.NetworkAdapter object at ...> <bacpypes3.npdu.NPDU object at ...>
        pduSource = <IPv4Address 192.168.1.20>
        npduDADR = <RemoteStation 100:0x12c96f460a7e>
DEBUG:bacpypes3.netservice.NetworkServiceAccessPoint:    - DADR is remote station
DEBUG:bacpypes3.netservice.NetworkServiceAccessPoint:    - forwardMessage: True
DEBUG:bacpypes3.netservice.NetworkServiceAccessPoint:    - found path via <bacpypes3.netservice.NetworkAdapter object at ...>
DEBUG:bacpypes3.sc.service.SCBVLLServiceAccessPoint:indication <bacpypes3.pdu.PDU object at ...>
        pduDestination = <LocalStation 0x12c96f460a7e>
```

The node sees that I-Am coming from `101:192.168.1.20`. It also learns that
router-1's VMAC is the way to network 101, so its ReadProperty request for the
device's name goes to router-1 with a DADR of `101:192.168.1.20`.
