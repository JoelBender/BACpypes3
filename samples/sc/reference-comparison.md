# BACnet/SC: the Java reference stack compared with bacpypes3

Reference: the BACnet/SC reference stack, BSCref 3.1 (August 2021, Java 8). Its SC code is in
`dev/src/java/dev/bscs/bacnet/bacnetsc/` (about 3,900 lines). It implements **135-2020 Annex AB**
(the code still uses the addendum's "YY" clause numbers) and the Network Port property names
*proposed* in Addendum cc. bacpypes3 implements **135-2024 Annex AB**. Some differences below come
from that gap, not from design choices.

This comparison was made by reading the reference source. Two bacpypes3 bugs it found have since
been fixed, see [Changes made in bacpypes3](#changes-made-in-bacpypes3). The rest of this document
describes bacpypes3 as it is now.

## How the pieces map

| Reference | bacpypes3 | Notes |
|---|---|---|
| `SCConnection`: one state machine for both the initiating and the accepting peer | `SCHubConnector` (initiating, `sc/service.py`) and `AcceptedConnection` (accepting, `sc/hub.py`) | The reference reads every message through one `handleEvent()` switch |
| `SCHubConnector`, two `SCConnection`s (primary and failover) | `SCHubConnector`, one connection plus a `_retry_primary` task | See failover below |
| `SCServer`, with subclasses `SCHubFunction` and `SCNodeSwitch` | `SCConnectionAcceptor`, with subclasses `SCHubFunction` and `SCDirectConnectAcceptor` | Same shape. The reference node switch *is* the acceptor; bacpypes3 has a separate `SCNodeSwitch` that owns one |
| `SCDirectConnector` | `DirectConnector` | Very different lifecycles, see below |
| `SCNode`, which handles Address-Resolution, Advertisement and must-understand, and dispatches | `SCBVLLServiceAccessPoint`, the connector's handlers and `SCNodeSwitch` | |
| `SCMessage`, `SCOption`, `SCPayload*` | `sc/bvll.py` | |
| `SCTLSManager` | `sc/tls.py` | |
| `SCProperties` (`sc.xxx` in a `.properties` file) | Network Port object properties (Clause 12.56) | The reference has no Network Port object, only a Device object |
| `SCErrorInjection`, about 50 one-shot faults | none | Useful for testing bacpypes3 |

Both stacks are single-threaded event loops: Java events and timers in the reference, asyncio in
bacpypes3.

## Differences that matter when the two stacks talk to each other

### Direct connections

1. **A duplicate-VMAC NAK on a direct Connect-Request.** The reference deliberately does *not*
   choose a new VMAC. It drops the direct connection and leaves it to the hub. Its source comment
   (`SCConnection.java:240`) says a buggy direct-connection acceptor shouldn't be able to force a
   VMAC change that invalidates every I-Am binding. bacpypes3 follows AB.6.2.2: it picks a new
   Random-48 VMAC and reconnects to the hub. The reference's `inject i-cr-dup` exercises this
   against bacpypes3.
2. **Reconnection.** The reference `SCDirectConnector` keeps the connection up until it is told to
   disconnect:
   - After a drop it waits `minimumReconnectTime` (5 s) and reconnects.
   - When it runs out of URIs, or resolution fails, it waits `addressResolutionDelay` (30 s) and
     starts over.

   bacpypes3 makes one attempt per URI and never reconnects. If bacpypes3 closes a direct
   connection that the reference initiated, expect the reference to be back within a few seconds.
3. **Checking who answered.** bacpypes3 checks that the Connect-Accept VMAC is the one it asked
   for, and tries the next URI if not. The reference doesn't check. It routes by the VMAC it asked
   for, whoever answered.
4. **Address resolution.** The reference caches Address-Resolution-ACKs for 600 s, and stores a
   NAK as an empty URI list. bacpypes3 resolves again on every `connect()`.
5. **VMACs on received direct-connection messages.** The 2024 prose says both VMACs are omitted.
   Figure AB-8 still shows "DA = A or Absent".

   | Received on a direct connection | Reference | bacpypes3 |
   |---|---|---|
   | Destination = this node | NAK HEADER_ENCODING_ERROR (accepted only with `sc.allowYY422destination`) | accepted |
   | Destination = another node | NAK HEADER_ENCODING_ERROR | silently discarded |
   | Broadcast | dropped (changed in 3.1, earlier versions NAKed) | discarded |
   | Originating VMAC present | NAK HEADER_ENCODING_ERROR, otherwise always overwritten with the peer's VMAC | NAK PARAMETER_OUT_OF_RANGE, without VMACs; the source is always the peer's VMAC |

   Neither stack lets a direct-connection peer claim to be another node. The two use different
   error codes for an originating VMAC: bacpypes3 follows the AB.3.1.5 rule for a control flag
   with an unexpected value.
6. **Ports in the shipped configurations.** TestHub advertises `http://…:4445`, `ws://…:4445` and
   `wss://…:4445`, in that order, as its direct-connect accept URIs. bacpypes3 tries them in order
   and spaces attempts to one VMAC by the minimum reconnect time. Expect two failures, and that
   wait twice, before the `wss` attempt.

### Hub connector and failover

7. **Returning to the primary.** Both stacks are make-before-break. They complete the whole
   BACnet/SC connection to the primary, Connect-Accept included, and only then send
   Disconnect-Request to the failover.
   - The reference keeps two `SCConnection`s and switches traffic to the primary as soon as it is
     connected.
   - bacpypes3 sends its Connect-Request on the new primary connection while the failover
     connection is still in use. After the Connect-Accept, it disconnects from the failover and
     takes over the primary connection without a second Connect-Request. The node is never
     reported as `no-hub-connection` in between. Messages it sends while the failover's
     Disconnect-Request waits for its ACK are dropped.
   - If the primary NAKs the Connect-Request or doesn't answer, bacpypes3 stays on the failover.
     A NAK of NODE_DUPLICATE_VMAC makes it choose a new VMAC, disconnect from the failover, and
     connect again, primary first.
8. **Losing an established primary.** The reference retries the primary immediately. bacpypes3
   waits `minimum_reconnect_time` first. Both try the primary before the failover, as AB.5.2
   requires.
9. **Announcements.** On every *primary* connection, the reference connector itself sends
   I-Am-Router-To-Network and Network-Number-Is, but not on a failover connection. The bacpypes3
   library sends neither; that code is commented out. The `sc-router.py` sample announces on both
   primary and failover connections.

### Accepting peer and hub function

10. **Keep-alive.**
    - The reference's accepting side closes after 610 s with no traffic in either direction (it
      restarts its timer on send too, a 3.1 fix).
    - bacpypes3 restarts its 600 s inactivity timer only on *receive*. When it expires, bacpypes3
      sends its own Heartbeat-Request and closes only if no ACK comes back. That's what 2024
      AB.5.3.1 requires: "test with a Heartbeat-Request prior to terminating".
    - **Verified.** With the hub's inactivity timeout at 3 s and the node heartbeat at 2 s, a node
      that only received broadcasts stayed connected for 8 s.
11. **Own VMAC.** The reference's accepting side NAKs NODE_DUPLICATE_VMAC for a Connect-Request
    that uses the port's own VMAC from a different UUID, at the hub function too. The bacpypes3
    hub function doesn't, following AB.6.2.1: the network port's own node "shall not be
    considered a connection peer unless it is currently connected to the local hub function by its
    hub connection". The bacpypes3 node switch does, because AB.6.2.1 makes the local BVLL entity
    a connection peer of the node switch. Against a bacpypes3 hub, a node using the hub's VMAC can take it before the
    hub's own node connects, and the hub's node then changes VMAC.
12. **A message to the hub function with no destination.** The reference NAKs
    HEADER_ENCODING_ERROR. bacpypes3 drops an NPDU silently, and NAKs Address-Resolution,
    Advertisement-Solicitation and proprietary messages with
    OPTIONAL_FUNCTIONALITY_NOT_SUPPORTED.

### Message validation, and the codes a tester will see

| Situation | Reference | bacpypes3 |
|---|---|---|
| Reserved control bits set | INCONSISTENT_PARAMETERS | PARAMETER_OUT_OF_RANGE |
| Data options on a message other than an NPDU | INCONSISTENT_PARAMETERS | PARAMETER_OUT_OF_RANGE |
| VMAC on a Connect, Disconnect or Heartbeat message | HEADER_ENCODING_ERROR | PARAMETER_OUT_OF_RANGE |
| Originating VMAC on a direct connection | HEADER_ENCODING_ERROR | PARAMETER_OUT_OF_RANGE |
| Connect-Request or Connect-Accept with no payload | PAYLOAD_EXPECTED | MESSAGE_INCOMPLETE (a decode failure) |
| Address-Resolution with a payload | INCONSISTENT_PARAMETERS | UNEXPECTED_DATA |
| Extra octets after a fixed payload | UNEXPECTED_DATA (as of 3.1) | UNEXPECTED_DATA |
| Encapsulated-NPDU with no NPDU | PAYLOAD_EXPECTED | PAYLOAD_EXPECTED |
| Unknown function | BVLC_FUNCTION_UNKNOWN | BVLC_FUNCTION_UNKNOWN |
| Proprietary-Message at a node | NAK BVLC_PROPRIETARY_FUNCTION_UNKNOWN (configurable) | dropped (AB.2.16 allows either) |
| Connect-Accept with the wrong Message ID | logged and ignored | not checked, except when returning to the primary hub, where it is ignored |

### Header options

13. **2020 options compared with 2024 options.**
    - The reference knows only Secure Path. It treats bit 6 as Must Understand in *both* option
      lists, and puts Secure Path (X'41') on every NPDU it sends.
    - Its application layer rejects any other must-understand data option with an Error of
      HEADER_NOT_UNDERSTOOD.
    - bacpypes3 has the 2024 options (Hello, Identity, Hint, Token). It reads bit 6 of a data
      option as Every Segment, and sends Hello in Connect-Request and Connect-Accept.
    - **Compatible both ways:**
      - The reference ignores destination options on connection messages, so it ignores Hello.
      - bacpypes3 accepts the reference's Secure Path.
      - The reference also encodes Secure Path as X'41'. bacpypes3 does the same, following the
        clause text (Every Segment), not Figure AB-5's X'01'.

### Sizes

14. **The peer's maximum is never enforced.**
    - The reference defaults to max BVLC 1600 and max NPDU 1497. It records the peer's maximums
      from Connect-Request and Connect-Accept but never uses them when sending.
    - bacpypes3 advertises 1497 and 1476, and *discards* received BVLC messages longer than 1497.
    - A full 1497-octet NPDU from the reference, plus its header and Secure Path option (about
      1508 octets), would be dropped silently by bacpypes3.
    - Raising `max-bvlc-length-accepted` on the bacpypes3 port avoids it.
    - Not tested live.

### TLS and certificates

15. **TLS.**
    - **Reference:**
      - TLS 1.3 by default, TLS 1.2 optional.
      - Plain `ws://` with `sc.allowPlain`, and `sc.noValidation` to turn verification off.
      - Its own trust manager accepts a certificate signed *directly* by a configured CA. It
        doesn't build a chain or check extended key usage.
      - Keys must be PKCS#8.
    - **bacpypes3:** TLS 1.3 only, `wss` only, OpenSSL verification with
      `VERIFY_X509_PARTIAL_CHAIN`. Trusting the reference's "Bar Signing CA"
      (`config/TestSigningCertificate.pem`) directly works.
    - **The reference's test certificates** are issued by Bar Signing CA, carry both serverAuth
      and clientAuth, and expire in 2048, so they meet bacpypes3's checks.

### Defaults

| Setting | Reference | bacpypes3 library | bacpypes3 samples |
|---|---|---|---|
| Heartbeat (initiating) | 300 s | 30 s | 60 s |
| Accepting inactivity | 610 s, then close | 600 s, then Heartbeat-Request | 600 s |
| Minimum / maximum reconnect | 5 s / 60 s | 10 s / 600 s | 2 s / 30 s |
| Connect wait / disconnect wait | 4 s / 2 s | 10 s / 10 s | 10 s / 10 s |
| Max BVLC / max NPDU | 1600 / 1497 | 1497 / 1476 | 1497 / 1476 |
| Direct connect enables | one `sc.directConnectEnable` for both | separate initiate and accept | |

## Practical notes for testing one against the other

- **Ports.** On one machine the shipped configurations collide.
  - The reference uses 4443 for the primary hub, 4444 for the failover hub, and 4445 and 4446 for
    its direct-connect binds.
  - The bacpypes3 samples use 4443 for the hub, 4444 for SC-Direct-A, and 4445 for the failover
    hub.
- **Failover testing.** The reference `TestHubs` app runs a primary and a failover hub in one
  process, with `pup`, `pdn`, `fup` and `fdn` commands. It's an easy way to exercise bacpypes3's
  failover.
- **Negative testing.** `inject` covers bad subprotocols, unknown or proprietary options,
  must-understand options, bad VMAC presence, non-binary frames, an oversized data option and a
  forced Connect-Request VMAC. Most of the validation table above can be checked against
  bacpypes3 this way.
- **Not yet done.** The Java applications haven't been run against bacpypes3. The launchers unpack
  a bundled JRE into the reference directory.

## Changes made in bacpypes3

These two came out of this comparison:

1. **An originating VMAC on a direct connection** (item 5). `SCNodeSwitch._deliver` used to take
   the originating VMAC from the message when there was one, so a direct-connection peer could
   claim to be any node. Now both ends of a direct connection NAK such a message with
   PARAMETER_OUT_OF_RANGE, without VMACs, and `_deliver` always uses the connection peer's VMAC.
2. **Make-before-break when returning to the primary hub** (item 7). bacpypes3 used to disconnect
   from the failover as soon as the primary's *WebSocket* opened, and only then send its
   Connect-Request. If that Connect-Request was NAKed or timed out, the failover connection was
   already gone. Now the Connect-Accept comes first.

Still open, as a judgment call:

3. Treating a direct-connection duplicate-VMAC NAK the way the reference does (item 1). That would
   deviate from AB.6.2.2. The current behavior is documented in [README.md](README.md).
