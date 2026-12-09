# BACnet/SC Samples

These samples build a small BACnet Secure Connect (BACnet/SC, Annex AB)
internetwork from JSON files with `Application.from_json()`:

- **sc-hub.py**: a device whose network port also performs the *hub function*.
  It accepts the hub connections of every node and forwards messages between
  them. Run it a second time with `--json sc-failover-hub.json` for a
  *failover hub*, which the other devices use while the primary hub is down.
- **sc-node.py**: a device that connects to the hub, looks for the other
  devices with Who-Is, and reads their names.
- **sc-router.py**: a BACnet router with two network ports. One is a node
  connected to the hub, the other is on a BACnet/IPv4 network. Run one router
  on each of two IPv4 networks and the networks are joined through the
  BACnet/SC network.
- **sc-direct.py**: a device whose node switch makes *direct connections*. One
  device accepts them, the other finds it through the hub, connects to it
  directly, and from then on sends its unicast messages to it without the hub.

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

Every node, including the hub device's own node, opens a TLS-secured
WebSocket to the hub function, and the hub function forwards each message to
its destination VMAC, or to every other node for a broadcast. A node can also
have a *node switch* (Clause AB.4), which keeps *direct connections* to other
nodes next to its hub connection. A unicast to a node with a direct
connection goes through that connection, and everything else, including every
broadcast, still goes through the hub. `sc-direct.py` shows this, the other
samples use only the hub.

Each node can also have a failover hub (Clause AB.5.2). When the node can't
reach its primary hub, it connects to the failover hub. While it's there it
keeps trying the primary hub, and goes back to it when it's reachable again.
In these samples the failover hub is a second hub device,
`sc-failover-hub.json`, at `wss://localhost:4445/`.

## The files

| File | Used by | Contents |
|---|---|---|
| `sc-hub.json` | `sc-hub.py` (default) | device,990 and a secure-connect port with the hub function enabled, the primary hub |
| `sc-failover-hub.json` | `sc-hub.py --json sc-failover-hub.json` | device,997, the same with the hub function on `localhost:4445`, the failover hub |
| `sc-node.json` | `sc-node.py` | device,991 and a secure-connect port |
| `sc-router-1.json` | `sc-router.py` (default) | device,992, a secure-connect port on network 100 and an IPv4 port on network 101 |
| `sc-router-2.json` | `sc-router.py --json sc-router-2.json` | device,993, the same with the IPv4 port on network 102 |
| `sc-direct-a.json` | `sc-direct.py` (default) | device,995 and a secure-connect port that accepts direct connections |
| `sc-direct-b.json` | `sc-direct.py --json sc-direct-b.json` | device,996 and a secure-connect port that initiates direct connections |
| `ca.pem` | every device | the signing CA, the issuer certificate of every operational certificate |
| `hub.pem`, `hub-key.pem` | `sc-hub.json` | the hub device's operational certificate and private key |
| `failover-hub.pem`, `failover-hub-key.pem` | `sc-failover-hub.json` | the failover hub device's certificate and key |
| `node.pem`, `node-key.pem` | `sc-node.json` | the node device's operational certificate and private key |
| `router-1.pem`, `router-1-key.pem` | `sc-router-1.json` | the first router's certificate and key |
| `router-2.pem`, `router-2-key.pem` | `sc-router-2.json` | the second router's certificate and key |
| `direct-a.pem`, `direct-a-key.pem` | `sc-direct-a.json` | the accepting device's certificate and key |
| `direct-b.pem`, `direct-b-key.pem` | `sc-direct-b.json` | the initiating device's certificate and key |
| `make-certs.py` | | generates all of the PEM files and copies the certificates into the JSON files |
| `cari.py` | | gets the certificates from a site CA instead, with CARI request and response files (Annex AA.2) |
| `reference-comparison.md` | | how bacpypes3 differs from the Java BACnet/SC reference stack |

### How a JSON file describes a device

Each JSON file has an `"application"` list with the objects of one device, and
`Application.from_json()` builds the device and its protocol stack from it:

- The **device object** has the `device-uuid`. Every BACnet/SC device needs one,
  and it has to stay the same across restarts.
- A **network port** with `"network-type": "secure-connect"` becomes an
  `SCNodeLinkLayer` that connects to `sc-primary-hub-uri`, or to
  `sc-failover-hub-uri` when the primary hub can't be reached. Its
  `mac-address` is the node's VMAC. Its `operational-certificate-file` and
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
- `sc-failover-hub.json` is a second hub device. Its hub function is on
  `localhost:4445`. Its own node uses the primary hub, `wss://localhost:4443/`,
  like every other node, and its own hub function as the failover hub. The
  node and the routers have `sc-failover-hub-uri` `wss://localhost:4445/`,
  and the direct connection devices have no failover hub.
- A router has a second network port, `"network-type": "ipv4"`, and both of its
  ports have a configured `network-number`.
- In `sc-direct-a.json` and `sc-direct-b.json` the port has
  `sc-direct-connect-initiate-enable` and `sc-direct-connect-accept-enable`,
  which give the link layer an `SCNodeSwitch`. The accepting port also has
  `sc-direct-connect-binding` (where the node switch listens,
  `localhost:4444`) and `sc-direct-connect-accept-uris`, the URIs it gives
  other nodes in an Address-Resolution-ACK (`wss://localhost:4444/`).

The private key is not a BACnet object. Each JSON file's `"BACpypes"` section
names it, relative to the JSON file:

```json
"BACpypes": {"color": false, "sc_private_key": "node-key.pem"}
```

The applications read that name themselves. `--sc-key` or the
`BACPYPES_SC_PRIVATE_KEY` environment variable takes precedence.

On Windows, install the `cryptography` extra to include `pywin32`. Generated
key files use a protected access control list granting access to the writing
account. Run the sample and its key enrollment under the same account.

### Addresses and network numbers

| Device | Instance | VMAC | Networks |
|---|---|---|---|
| SC-Hub | 990 | `02a0b0c0d0e0` | 100 (not configured) |
| SC-Failover-Hub | 997 | `628920a5dc6b` | 100 (not configured) |
| SC-Node | 991 | `12c96f460a7e` | 100 (not configured) |
| SC-Router-1 | 992 | `524eb1cc9092` | 100, 101 |
| SC-Router-2 | 993 | `32b478429342` | 100, 102 |
| SC-Direct-A | 995 | `0203e6c09567` | 100 (not configured) |
| SC-Direct-B | 996 | `b2114d005c64` | 100 (not configured) |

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
the File objects of each JSON file. Each certificate has the device identity
of Clause 17.3 as a Subject Alternative Name, the same one `cari.py` gives it
(see below). The CA's private key is not kept, so every run replaces every
certificate. TLS host name checking is off (the devices
authenticate each other with their certificates and the CA), so the same
certificates work wherever the hub runs.

#### Certificates from a site CA

On a real site the devices' certificates come from the site's certificate
authority (CA). Annex AA.2 defines the file that goes to the CA and the one
that comes back. It's the Certificate Authority Requirements Interchange
(CARI) file, a zip file of a `cert1/` folder, sent by whatever means the site
uses. `cari.py` makes the request for the sample devices, acts as a test CA,
and installs the response:

```bash
python cari.py request              # writes cari-request.zip
python cari.py sign cari-request.zip --new-ca   # the test CA, writes cari-response.zip
python cari.py install cari-response.zip
```

- **request** generates a new private key and a certificate signing request
  (CSR) for each device's secure-connect port. The CSR goes into the port's
  certificate signing request File object (file,4) and into the request file
  as `cert1/device-<instance>/port-<id>/csr-<name>.pem`, for example
  `cert1/device-992/port-1/csr-sc-router-1.pem`. The CSR keeps the subject of
  the device's current certificate. The routers get an empty `router/`
  folder, and the two hub devices an empty `hub/` folder in their port
  folder. The new key is kept as `<key file>.pending`, so the devices keep
  working with their current certificates until the new ones are installed.
  `--json` picks the devices, the default is all of them. `--include-keys`
  also puts the private keys in the request file, which AA.2 allows, as
  `key-<name>.pem`.
- **sign** is a stand-in for the site CA. It writes the response file: the
  request with an `opr-<name>.pem` certificate next to each CSR, the CA
  certificate as `issuer/iss-1.pem`, `response-notes.txt`, and `errors.txt`
  with a tab-separated line for each CSR it couldn't sign. Each certificate
  has the device identity of Clause 17.3 as a Subject Alternative Name, made
  from the folders: `bacnet://991`, `bacnet://992?router`,
  `bacnet://990?hub`. bacpypes3 doesn't check it when it accepts a
  connection, and by default Clause AB.7.4 doesn't allow that check.
  `make-certs.py` doesn't keep its CA's private key, so the first `sign`
  needs `--new-ca`. That writes `ca.pem` and `ca-key.pem`, which later runs
  use. With a new CA, request and install every device, because the devices
  only trust the CA in their issuer File objects.
- **install** makes the same checks as a device does when it activates a new
  certificate (see below): the certificate is for the new private key, is
  directly signed by one of the issuers (Clause AB.7.4.1), and is valid now.
  Then it copies the
  certificate into the operational certificate File object (file,1),
  `iss-1.pem` and `iss-2.pem` into the issuer File objects (file,2 and
  file,3), and empties the CSR. It replaces the private key and the device's
  PEM copy, and writes the issuers to `ca.pem`. A device whose CSR wasn't
  signed is left as it is, with its pending key.

To try your own CA, send it `cari-request.zip` and install the response it
returns. Your CA has to sign the certificates *directly*, with no
intermediate CA between them (Clause AB.7.4.1). If they have an extended key
usage, it needs both serverAuth and clientAuth, because OpenSSL checks it. A
device initiates connections, and a port with a hub function or a node switch
also accepts them.

The file format is in the library, `bacpypes3.sc.cari`, and the key, CSR and
certificate checks are in `bacpypes3.sc.certificate`, which needs the
`cryptography` extra (`pip install bacpypes3[cryptography]`). `cari.py` uses
both.

#### Replacing a certificate on a running device

`cari.py` edits the JSON files while the devices are stopped. A running
device can also have its certificate replaced over the network, the way
Clause 19.8.3.2 describes it. Here "device A" is the workstation doing the
replacing:

1. Device A writes GENERATE_CSR_FILE to the port's Command property. The
   device generates a new key pair, keeps the new key as
   `<key file>.pending`, and writes a CSR with the subject of its current
   certificate into the CSR File object (file,4).
2. Device A reads file,4 with AtomicReadFile and has the CSR signed.
3. Device A writes the new certificate into file,1, and any new issuer
   certificates into file,2 and file,3, with AtomicWriteFile. To replace
   the whole file, first write File_Size 0. Writing these File objects sets
   the port's Changes_Pending property.
4. Optionally, device A writes VALIDATE_CHANGES to Command and reads
   Command_Validation_Result. The device makes the checks of the next step
   and changes nothing. The result is OBJECT / SUCCESS, or the error with
   the SECURITY class for the check that failed, with
   Operational_Certificate_File as the property and the reason as the
   details (Clause 12.56.18). To back out instead, device A writes
   DISCARD_CHANGES. That puts back the certificate File objects as they
   were when Changes_Pending was last FALSE and sets it to FALSE. It
   doesn't restart any connection. The pending key and the CSR stay, so the
   CA's certificate for them can still be written later.
5. Device A sends ReinitializeDevice with ACTIVATE_CHANGES
   (`await app.reinitialize_device(address, "activate-changes")`). The
   device checks the certificate against the pending key, then the current
   key. It must also be directly signed by one of the issuers and valid
   now. If a check fails, nothing changes and the request fails with
   PROPERTY / INVALID_CONFIGURATION_DATA (Clause 16.4). Otherwise the device
   answers first, then the new key replaces the one in use, and every
   connection of the port is re-established with the new certificate
   (Clause AB.7.4.1.3).

An application can also activate its own changes with
`await app.activate_changes()`. That raises an error with the SECURITY class
that names the check that failed. bacpypes3 supports only ACTIVATE_CHANGES.
COLDSTART, WARMSTART and the backup and restore states return SERVICES /
OPTIONAL_FUNCTIONALITY_NOT_SUPPORTED. While a Network Port command is in
progress the request returns DEVICE / CONFIGURATION_IN_PROGRESS. When the
device object has a `_reinitialize_password` attribute, the request needs
that password, like `_dcc_password` for DeviceCommunicationControl.

A port that trusts the new CA needs it in an issuer File object before the
devices switch to certificates from that CA. Do the hubs first, as
`tests/test_sc/test_certificate_management.py` does.

GENERATE_CSR_FILE, VALIDATE_CHANGES and DISCARD_CHANGES are supported when
the certificates are in File objects, the private key is a file (`sc_private_key`), and the
`cryptography` package is installed. GENERATE_CSR_FILE also needs a CSR File
object on the port. Writing any other command returns
OPTIONAL_FUNCTIONALITY_NOT_SUPPORTED. While Changes_Pending is TRUE,
GENERATE_CSR_FILE returns INVALID_VALUE_IN_THIS_STATE, and VALIDATE_CHANGES
and DISCARD_CHANGES can still be written (Clause 12.56). These File objects can be written by
anyone who can reach the device. The sample devices don't restrict that.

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
own node, and the state of its own node's hub connector:

```
SC-Hub (device,990)
hub function on localhost:4443
hub connections:
    02a0b0c0d0e0  connected  127.0.0.1 port 50096
hub connector: connected-to-primary wss://localhost:4443/
hub connections:
    02a0b0c0d0e0  connected  127.0.0.1 port 50096
    12c96f460a7e  connected  127.0.0.1 port 50108
```

The node finds the hub device:

```
SC-Node (device,991)
connecting to wss://localhost:4443/
connected to wss://localhost:4443/ as 0x12c96f460a7e
    device,990 'SC-Hub' at 0x02a0b0c0d0e0
```

When the node stops with Ctrl-C its entry becomes `not-connected`. If the
process is killed instead, the entry becomes `disconnected-with-errors`.

### A direct connection between two nodes

```bash
python sc-hub.py
python sc-direct.py
python sc-direct.py --json sc-direct-b.json --peer 995
```

The first `sc-direct.py` is SC-Direct-A. It connects to the hub like any node,
and its node switch also listens for direct connections:

```
SC-Direct-A (device,995)
accepts direct connections at ['wss://localhost:4444/']
connecting to wss://localhost:4443/
connected as 0x0203e6c09567
```

The second is SC-Direct-B. With `--peer 995` it:

1. finds device 995 with Who-Is, and reads its name through the hub,
2. asks A for the URIs where it accepts direct connections. The
   Address-Resolution message goes to A's VMAC through the hub, and A answers
   with an Address-Resolution-ACK carrying its
   `sc-direct-connect-accept-uris` (Clause AB.4.1),
3. opens a WebSocket to that URI with the direct connection subprotocol,
   `dc.bsc.bacnet.org`, and exchanges Connect-Request and Connect-Accept with
   A, as a node does with the hub,
4. reads the name again, and this time the request and the answer go through
   the direct connection.

```
SC-Direct-B (device,996)
initiates direct connections
connecting to wss://localhost:4443/
connected as 0xb2114d005c64
through the hub: device,995 'SC-Direct-A'
0x0203e6c09567 accepts direct connections at ['wss://localhost:4444/']
direct connections:
    wss://localhost:4444/ not-connected peer ?
direct connections:
    wss://localhost:4444/ connected peer 0203e6c09567
direct connection to 0x0203e6c09567 established
direct: device,995 'SC-Direct-A'
```

Each `direct connections:` list is the port's
`SC_Direct_Connect_Connection_Status` property, printed when it changes. On
A the entry for an accepted connection has no URI:

```
direct connections:
    (accepted) connected peer b2114d005c64
```

The connection stays up until one of the devices stops. Then the entry on
both sides becomes `not-connected`, and unicast messages between them go
through the hub again. The node switch doesn't reconnect by itself, run B
again to make a new direct connection. If A isn't running, B prints
`device 995 not found`. If the peer doesn't accept direct connections, the
Address-Resolution is answered with a NAK, and B prints that the address
resolution failed.

To run the two devices on different machines, give the accepting device a
binding on every interface and a URI the other machine can reach:

```bash
python sc-direct.py --hub wss://hub.example.org:4443/ \
    --binding :4444 --accept-uri wss://a.example.org:4444/
python sc-direct.py --json sc-direct-b.json --peer 995 \
    --hub wss://hub.example.org:4443/
```

To test direct connections against another BACnet/SC implementation, see
[Direct connection behavior](#direct-connection-behavior) for the choices
this implementation makes where Annex AB leaves them open.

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
interface. `--hub` overrides `sc-primary-hub-uri` and `--failover-hub`
overrides `sc-failover-hub-uri`. `sc-node.py` takes both too.

The router prints its ports; here `host` is 192.168.1.10:

```
SC-Router-1 (device,992)
    network 100 secure-connect at 0x524eb1cc9092
    network 101 ipv4 at 192.168.1.10
hub connector: connected-to-primary wss://hub.example.org:4443/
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

### Failing over to a second hub

Start the failover hub along with the primary hub, then the routers and the
node as before:

```bash
python sc-hub.py
python sc-hub.py --json sc-failover-hub.json
python sc-router.py --json sc-router-1.json --address host:47808
python sc-router.py --json sc-router-2.json --address host:47809
python sc-node.py
```

```
   primary hub  sc-hub.py (990)                failover hub  sc-hub.py --json
   hub function localhost:4443                 sc-failover-hub.json (997)
        ^  ^  ^  ^                             hub function localhost:4445
        |  |  |  |                                  ^
        |  |  |  +--- the failover hub's node  - - -+  (only while the
        |  |  +------ sc-router.py (992)       - - -+   primary is down)
        |  +--------- sc-router.py (993)       - - -+
        +------------ sc-node.py (991)         - - -+
```

The failover hub's own node is an ordinary node of the primary hub, so with
the primary hub running the failover hub has only that one connection:

```
SC-Failover-Hub (device,997)
hub function on localhost:4445
hub connector: connected-to-primary wss://localhost:4443/
```

Now stop the primary hub with Ctrl-C. It disconnects every node. Each node's
next attempt to connect to the primary hub fails, so it connects to the
failover hub right away. The routers print:

```
hub connector: connected-to-primary wss://localhost:4443/
hub connector: no-hub-connection
hub connector: connected-to-failover wss://localhost:4445/
```

The failover hub's own node also moves to it, and its connection list fills
up:

```
hub connector: connected-to-failover wss://localhost:4445/
hub connections:
    628920a5dc6b  connected  127.0.0.1 port 41780
    32b478429342  connected  127.0.0.1 port 41786
    524eb1cc9092  connected  127.0.0.1 port 41798
```

Each router announces its networks again with I-Am-Router-To-Network when it
connects to the failover hub. The routers keep their VMACs, so the routes they
learned through the primary hub still work, and a node started now finds the
same devices through the failover hub, including the devices on the IPv4
networks:

```
SC-Node (device,991)
connecting to wss://localhost:4443/
connected to wss://localhost:4445/ as 0x12c96f460a7e
    device,997 'SC-Failover-Hub' at 0x628920a5dc6b
    device,992 'SC-Router-1' at 0x524eb1cc9092
    device,993 'SC-Router-2' at 0x32b478429342
    device,1234 'LAN-Device' at 101:192.168.1.20
```

While on the failover hub, each node keeps trying the primary hub. The first
attempt is after `sc-minimum-reconnect-time` (2 seconds), and the time between
attempts doubles up to `sc-maximum-reconnect-time` (30 seconds). Start the
primary hub again. On each node's next attempt the primary hub accepts its
Connect-Request, then the node disconnects from the failover hub and is back
on the primary hub (Clause AB.5.2). The failover hub connection stays in use
until the primary hub has accepted, so the node is never without a hub:

```
hub connector: connected-to-failover wss://localhost:4445/
hub connector: connected-to-primary wss://localhost:4443/
```

If the primary hub answers the Connect-Request with a NAK, or doesn't answer
within `sc-connect-wait-timeout`, the node stays on the failover hub and tries
again later. A NAK of `node-duplicate-vmac` is the exception: the node chooses
a new VMAC, disconnects from the failover hub, and connects again with it,
primary hub first.

Some things to know when trying this:

- **Nodes move one at a time.** Each node fails over and returns on its own
  schedule. Until they are all on the same hub, a node on one hub can't
  reach a node on the other one. After the primary hub comes back,
  router-1 and router-2 can be on different hubs for up to
  `sc-maximum-reconnect-time`, because each one retries on its own timer.
  Traffic between networks 101 and 102 stops until they are both back.
- **A failover hub is only used when the primary can't be reached.** It
  doesn't help when the primary hub is running but one node can't reach it
  over the network. That node connects to the failover hub, which the other
  nodes aren't using.
- **The failover hub needs to be running.** If neither hub can be reached, a
  node keeps alternating between them, waiting longer between rounds, and
  `no-hub-connection` stays until one of them answers.
- **On different machines.** Bind the failover hub to every interface, and
  point its own node at the primary hub on the other machine:

  ```bash
  python sc-hub.py --json sc-failover-hub.json --binding :4445 \
      --hub wss://hub.example.org:4443/ \
      --failover-hub wss://failover.example.org:4445/
  python sc-router.py --json sc-router-1.json --address host \
      --hub wss://hub.example.org:4443/ \
      --failover-hub wss://failover.example.org:4445/
  ```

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

## Direct connection behavior

Annex AB leaves several parts of direct connections to the implementation,
starting with when to make one (Clause AB.4). These are the choices bacpypes3
makes. They matter when you test the samples against your own implementation.
The *initiating peer* opens the direct connection and the *accepting peer*
accepts it.

### When bacpypes3 is the initiating peer

- **Only on request.** A direct connection is made only when the application
  calls `SCNodeSwitch.connect(vmac)`, which is what `sc-direct.py --peer`
  does. Sending a unicast never starts one, and neither does receiving
  one from a node.
- **Where the URIs come from.** `connect()` uses, in this order: the URIs
  passed to it, the URIs configured for that VMAC (the `direct_connect_uris`
  argument of `SCNodeLinkLayer`, a dict of VMAC to URIs, which takes
  precedence over Address-Resolution, Clause AB.1.5.1), or the URIs in the
  node's Address-Resolution-ACK, asked for through the hub. An empty
  WebSocket-URIs field means there is nothing to connect to, and
  `connect()` returns False. A NAK or no answer is the same.
- **One attempt per URI.** The URIs are tried in order, one attempt each, and
  `connect()` returns after the first one that connects. If the Connect-Accept
  has a VMAC other than the one asked for, that connection is disconnected
  and the next URI is tried.
- **Reconnect timeout.** Attempts to the same VMAC, including attempts to
  different URIs, are at least `SC_Minimum_Reconnect_Time` apart.
- **No automatic reconnect.** When a direct connection closes, for any
  reason, it is not opened again. Unicasts to that node go through the hub
  until the application calls `connect()` again. The connection's entry in
  `SC_Direct_Connect_Connection_Status` stays, as `not-connected`,
  `disconnected-with-errors` or `failed-to-connect`.
- **A duplicate VMAC.** If the accepting peer answers the Connect-Request
  with a NAK of `node-duplicate-vmac`, the node chooses a new Random-48 VMAC
  (Clause AB.6.2.2), and its *hub connection* is disconnected and connected
  again with the new VMAC. So if your accepting peer sends this NAK, expect
  the node to show up at the hub with a different VMAC.
- **Heartbeats.** Like a hub connection, the direct connection sends a
  Heartbeat-Request when it has been idle for `SC_Heartbeat_Timeout`.
- **Disconnecting.** `SCNodeSwitch.disconnect(vmac)` sends a
  Disconnect-Request and returns when the Disconnect-ACK arrives or the
  disconnect wait timeout ends. Until then unicasts still go through the
  direct connection.

### When bacpypes3 is the accepting peer

- **Address-Resolution.** A node that accepts direct connections answers an
  Address-Resolution, through the hub or through a direct connection, with an
  Address-Resolution-ACK. Its WebSocket-URIs field is
  `SC_Direct_Connect_Accept_URIs` separated by spaces, an empty string if
  there are none. A node that doesn't accept them answers with a NAK of
  `optional-functionality-not-supported`. The Advertisement's direct
  connection flag says which one it is.
- **Subprotocol.** The node switch only accepts the direct connection
  subprotocol, `dc.bsc.bacnet.org`. A WebSocket handshake with only the hub
  subprotocol is refused.
- **This node's VMAC.** The node itself counts as one of the node switch's
  peers (Clause AB.6.2.1), so a Connect-Request with the accepting node's own
  VMAC gets a NAK of `node-duplicate-vmac`. A Connect-Request with the VMAC of
  another direct connection, from a different Device UUID, gets the same
  NAK.
- **A known Device UUID.** A Connect-Request from a Device UUID that already
  has a direct connection *replaces* it, whether this node initiated or
  accepted that connection (Clause AB.6.2.3). The old connection gets a
  Disconnect-Request.
- **One connection per pair of nodes** (Clause AB.4). If an initiated
  connection comes up to a node that already has a direct connection, the
  new one is closed and the existing one stays. Two nodes initiating to each
  other at the same time is not arbitrated: depending on timing, the
  replacement rule above and this one can leave one connection or none.
  Call `connect()` again if none is left.
- **Messages received.** An Encapsulated-NPDU on a direct connection is from
  the connection's peer, and goes up the stack with the peer's VMAC as the
  originating VMAC. A message with no destination VMAC, or this node's
  VMAC, is accepted. A broadcast, or a message for any other VMAC, is
  discarded (Clause AB.4.2.2). This node sends messages on a direct
  connection with both VMACs omitted.
- **An originating VMAC.** A message on a direct connection that has an
  originating VMAC, even the peer's own, gets a NAK of
  `parameter-out-of-range` without VMACs, and isn't processed (Clauses
  AB.3.1.5 and AB.4.2.2). The connection stays up. This is the same whether
  bacpypes3 initiated or accepted the connection. Other implementations may
  use `header-encoding-error` for this.
- **Inactivity.** An accepted connection with no messages at all for 600
  seconds is closed. That's the `inactivity_timeout` default of
  `SCNodeSwitch`, and an initiating peer that sends heartbeats never reaches
  it.
- **Failed requests.** Rejected Connect-Requests are listed in
  `SC_Failed_Connection_Requests`, along with those of the hub function if
  the port has one.

### Testing with your own implementation

- **Certificates.** Your device has to trust `ca.pem`, and the sample
  devices have to trust your issuer. Put your issuer's PEM certificate in the
  second issuer certificate File object (`file,3`, empty in these samples),
  and the sample device trusts both. Running `make-certs.py` empties it
  again.
- **bacpypes3 accepting.** Run `sc-direct.py` with `--binding :4444` and
  `--accept-uri wss://<this host>:4444/`, and have your device resolve VMAC
  `0203e6c09567` and connect to it.
- **bacpypes3 initiating.** Run
  `sc-direct.py --json sc-direct-b.json --peer <your device instance>`. Your
  device has to answer the Who-Is, and the Address-Resolution with its accept
  URIs, through the hub.
- **Compared with the reference stack.**
  [reference-comparison.md](reference-comparison.md) lists where bacpypes3
  and the Java BACnet/SC reference stack (BSCref 3.1) behave differently,
  including the error codes each one sends, and notes on testing one against
  the other.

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
| Node switch (only with direct connections) | `SCNodeSwitch` | `bacpypes3.sc.switch.SCNodeSwitch` |
| Hub connection | `SCHubConnector` (the WebSocket) | `bacpypes3.sc.service.SCHubConnector` |

The hub function is not in the stack. It is a WebSocket server next to it,
with one `HubConnection` per node. Its accepting side is shared with the node
switch, so a few of the lines come from the base classes:

| Object | Logger |
|---|---|
| `SCHubFunction` | `bacpypes3.sc.hub.SCHubFunction` (forwarding) |
| `SCConnectionAcceptor`, its base class | `bacpypes3.sc.hub.SCConnectionAcceptor` (accepting connections, Connect-Request) |
| `HubConnection` | `bacpypes3.sc.hub.HubConnection` |
| `AcceptedConnection`, its base class | `bacpypes3.sc.hub.AcceptedConnection` (each message received) |

The node switch's direct connections are also next to the stack, below
`SCNodeSwitch`:

| Object | Logger |
|---|---|
| `DirectConnector`, an initiated connection (an `SCHubConnector`) | `bacpypes3.sc.switch.DirectConnector` and `bacpypes3.sc.service.SCHubConnector` |
| `SCDirectConnectAcceptor`, accepts connections | `bacpypes3.sc.hub.SCConnectionAcceptor` |
| `DirectConnection`, an accepted connection | `bacpypes3.sc.hub.AcceptedConnection` |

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
python sc-hub.py --debug bacpypes3.sc.hub.SCHubFunction \
    bacpypes3.sc.hub.SCConnectionAcceptor bacpypes3.sc.hub.AcceptedConnection
```

`AcceptedConnection` and `SCConnectionAcceptor` show each node's
Connect-Request and Disconnect-Request. `SCHubFunction` shows each forwarded
message. A broadcast goes to every connection except the one it came from,
and a unicast goes to one:

```
DEBUG:bacpypes3.sc.hub.AcceptedConnection:message <HubConnection ? awaiting-request> <bacpypes3.sc.bvll.ConnectRequest object at ...>
DEBUG:bacpypes3.sc.hub.SCConnectionAcceptor:_connect_request 12c96f460a7e 3af64b3d-d37a-47c2-ac2f-337dfbeecdb6
DEBUG:bacpypes3.sc.hub.SCHubFunction:    - broadcast from 12c96f460a7e to 3
DEBUG:bacpypes3.sc.hub.SCHubFunction:    - unicast from 02a0b0c0d0e0 to 12c96f460a7e
DEBUG:bacpypes3.sc.hub.SCHubFunction:    - unicast from 32b478429342 to 12c96f460a7e
DEBUG:bacpypes3.sc.hub.SCHubFunction:    - unicast from 524eb1cc9092 to 12c96f460a7e
```

That's the node's Who-Is going to the hub's node and both routers, then their
I-Am messages coming back.

### A direct connection

Run the hub with its forwarding turned on, and the two direct connection
devices with their node switches and the layers around them:

```bash
python sc-hub.py --debug bacpypes3.sc.hub.SCHubFunction
python sc-direct.py --debug bacpypes3.sc.switch.SCNodeSwitch \
    bacpypes3.sc.hub.SCConnectionAcceptor bacpypes3.sc.hub.AcceptedConnection
python sc-direct.py --json sc-direct-b.json --peer 995 --debug \
    bacpypes3.sc.bvll.BVLLCodec bacpypes3.sc.switch.SCNodeSwitch \
    bacpypes3.sc.switch.DirectConnector bacpypes3.sc.service.SCHubConnector
```

The hub forwards B's Who-Is, A's I-Am, the first ReadProperty request and
its answer, and the Address-Resolution and its ACK. Nothing after that: the
second ReadProperty doesn't go through the hub.

```
DEBUG:bacpypes3.sc.hub.SCHubFunction:    - broadcast from b2114d005c64 to 2
DEBUG:bacpypes3.sc.hub.SCHubFunction:    - unicast from 0203e6c09567 to b2114d005c64
DEBUG:bacpypes3.sc.hub.SCHubFunction:    - unicast from b2114d005c64 to 0203e6c09567
DEBUG:bacpypes3.sc.hub.SCHubFunction:    - unicast from 0203e6c09567 to b2114d005c64
DEBUG:bacpypes3.sc.hub.SCHubFunction:    - unicast from b2114d005c64 to 0203e6c09567
DEBUG:bacpypes3.sc.hub.SCHubFunction:    - unicast from 0203e6c09567 to b2114d005c64
```

On B, the Address-Resolution-ACK comes back from A through the hub, with A's
VMAC as the originating VMAC and its URIs as the payload:

```
DEBUG:bacpypes3.sc.service.SCHubConnector:address_resolution <SecureConnectAddress 0x0203e6c09567>
DEBUG:bacpypes3.sc.service.SCHubConnector:_fsm_message <bacpypes3.sc.bvll.AddressResolutionACK object at ...>
        bvlcFunction = 3
        bvlcControlFlags = 8
        bvlcOriginatingVirtualAddress = <VirtualAddress 0x0203e6c09567>
        websocket_uris = 'wss://localhost:4444/'
```

The direct connection is a `DirectConnector`, which is an `SCHubConnector`
for one URI, so its lines come from both loggers. It connects the same way
B connected to the hub, and the Connect-Accept has A's VMAC:

```
DEBUG:bacpypes3.sc.switch.DirectConnector:run 'wss://localhost:4444/'
DEBUG:bacpypes3.sc.service.SCHubConnector:_connect 'wss://localhost:4444/'
DEBUG:bacpypes3.sc.service.SCHubConnector:_fsm_message <bacpypes3.sc.bvll.ConnectAccept object at ...>
        bvlcFunction = 7
        vmac_address = <VirtualAddress 0x0203e6c09567>
INFO:bacpypes3.sc.switch.SCNodeSwitch:direct connection to 0203e6c09567 at wss://localhost:4444/
```

The second ReadProperty goes down the stack as before. The codec encodes an
Encapsulated-NPDU for A's VMAC, `01 04 00 05 02 03 e6 c0 95 67 ...`, the
destination VMAC present. The node switch finds a direct connection to that
VMAC and sends the message to it instead of to the hub connector. A direct
connection has only one node at the other end, so the switch takes out the
VMAC (Clause AB.4.2), and the message on the wire is
`01 00 00 05 01 04 02 45 ...`, control flags 0:

```
DEBUG:bacpypes3.sc.bvll.BVLLCodec:indication <bacpypes3.sc.bvll.EncapsulatedNPDU object at ...>
        bvlcDestinationVirtualAddress = <SecureConnectAddress 0x0203e6c09567>
DEBUG:bacpypes3.sc.bvll.BVLLCodec:    - pdu: <bacpypes3.pdu.PDU object at ...>
        pduData = x'01.04.00.05.02.03.e6.c0.95.67.01.04.02.45.01.0c.0c.02.00.03...'
DEBUG:bacpypes3.sc.switch.SCNodeSwitch:indication: direct to 0203e6c09567
```

On A, the message arrives on the accepted `DirectConnection` without any
VMACs, so the node switch passes it up as coming from the connection's peer,
B. A's answer goes back down through the same connection:

```
DEBUG:bacpypes3.sc.hub.AcceptedConnection:message <DirectConnection b2114d005c64 connected> <bacpypes3.sc.bvll.EncapsulatedNPDU object at ...>
        bvlcControlFlags = 0
        pduData = x'01.04.02.45.01.0c.0c.02.00.03.e3.19.4d'
DEBUG:bacpypes3.sc.switch.SCNodeSwitch:_deliver: direct from b2114d005c64
DEBUG:bacpypes3.sc.switch.SCNodeSwitch:indication: direct to b2114d005c64
```

Back on B, the answer also arrives without VMACs (control flags 0). The node
switch adds A's VMAC as the originating VMAC (control flags 8) before the
codec decodes it, so the layers above can't tell it from a message that came
through the hub:

```
DEBUG:bacpypes3.sc.service.SCHubConnector:_fsm_message <bacpypes3.sc.bvll.EncapsulatedNPDU object at ...>
        bvlcControlFlags = 0
DEBUG:bacpypes3.sc.switch.SCNodeSwitch:_deliver: direct from 0203e6c09567
DEBUG:bacpypes3.sc.bvll.BVLLCodec:confirmation <bacpypes3.pdu.PDU object at ...>
        pduData = x'01.08.00.03.02.03.e6.c0.95.67.01.00.30.01.0c.0c.02.00.03.e3...'
DEBUG:bacpypes3.sc.bvll.BVLLCodec:    - lpdu: <bacpypes3.sc.bvll.EncapsulatedNPDU object at ...>
        bvlcControlFlags = 8
        bvlcOriginatingVirtualAddress = <VirtualAddress 0x0203e6c09567>
```

### Failing over and back

```bash
python sc-router.py --json sc-router-1.json --address host:47808 --debug \
    bacpypes3.sc.service.SCHubConnector
```

When the primary hub stops, the connector's next attempt to connect to it is
refused, so it connects to the failover hub. It then starts trying the primary
hub again:

```
WARNING:bacpypes3.sc.service.SCHubConnector:connect to wss://localhost:4443/ failed: ConnectionRefusedError(111, "Connect call failed ('127.0.0.1', 4443)")
DEBUG:bacpypes3.sc.service.SCHubConnector:_connect 'wss://localhost:4445/'
DEBUG:bacpypes3.sc.service.SCHubConnector:_handle_connect_accept <bacpypes3.sc.bvll.ConnectAccept object at ...>
hub connector: connected-to-failover wss://localhost:4445/
DEBUG:bacpypes3.sc.service.SCHubConnector:_retry_primary
DEBUG:bacpypes3.sc.service.SCHubConnector:_connect 'wss://localhost:4443/'
DEBUG:bacpypes3.sc.service.SCHubConnector:    - primary still unavailable: ConnectionRefusedError(111, "Connect call failed ('127.0.0.1', 4443)")
```

When the primary hub is back, the connector sends its Connect-Request on the
new connection while the failover hub connection is still the one in use.
Only after the Connect-Accept does it disconnect from the failover hub with a
Disconnect-Request. Then the run loop takes over the primary hub connection,
without sending a second Connect-Request:

```
DEBUG:bacpypes3.sc.service.SCHubConnector:_connect 'wss://localhost:4443/'
DEBUG:bacpypes3.sc.service.SCHubConnector:_primary_handshake
DEBUG:bacpypes3.sc.service.SCHubConnector:    - primary hub accepted
DEBUG:bacpypes3.sc.service.SCHubConnector:_disconnect
DEBUG:bacpypes3.sc.service.SCHubConnector:_fsm_message <bacpypes3.sc.bvll.DisconnectACK object at ...>
DEBUG:bacpypes3.sc.service.SCHubConnector:_close_connection
DEBUG:bacpypes3.sc.service.SCHubConnector:_handle_connect_accept <bacpypes3.sc.bvll.ConnectAccept object at ...>
hub connector: connected-to-primary wss://localhost:4443/
```

Messages from the primary hub that arrive before the run loop takes over wait
in the WebSocket connection. Messages the node sends while the
Disconnect-Request is waiting for its ACK are dropped, as on any connection
that is being disconnected.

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
