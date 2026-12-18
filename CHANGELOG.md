# Changelog

Notable changes to BACpypes3. Each release also has the full list of merged
pull requests on the [GitHub releases](https://github.com/JoelBender/BACpypes3/releases)
page.

## Unreleased

### Behavior changes

- **`read_property_multiple()` can return exceptions as values.** When a
  device returns a value that cannot be decoded, for example an empty
  `object-name` (which must be at least one character), that one result
  now carries the exception in the value slot of its
  `(object_identifier, property_identifier, property_array_index, value)`
  tuple, and a warning is logged. Previously the exception was raised and
  every other value in the response was lost
  ([#42](https://github.com/JoelBender/BACpypes3/issues/42)).

  Code that processes the results and only checks for `ErrorType` should
  also check for exceptions:

  ```python
  for objid, prop, index, value in await app.read_property_multiple(...):
      if isinstance(value, ErrorType):
          ...  # the device returned an error for this property
      elif isinstance(value, Exception):
          ...  # the device returned a value that could not be decoded
      else:
          ...
  ```

  `BatchRead` callbacks receive the exception for just that point, and the
  MCP `read_property_multiple` tool returns it as an entry with `error` and
  `type` keys instead of `value`.

- **IPv4 BBMDs check who sent a broadcast.** A `BIPBBMD` relays a
  Forwarded-NPDU only when it comes from a peer in its BDT, and distributes
  a Distribute-Broadcast-To-Network only when it comes from a registered
  foreign device. Any other sender gets a Distribute-Broadcast-To-Network
  NAK (`0x0060`) (Annex J.4.5). Previously both were relayed from any
  sender. A BBMD that should accept forwarded broadcasts from another BBMD
  now needs that BBMD in its BDT. The IPv6 BBMD already behaved this way
  ([#228](https://github.com/JoelBender/BACpypes3/pull/228)).

- **Routers announce themselves at start-up.** An `Application` built with
  `from_object_list()`, `from_json()` or `from_args()` that routes between
  networks broadcasts an I-Am-Router-To-Network on each port once its link
  layers are ready (Clause 6.6.2). Set `Application._startup_disabled` or
  `NetworkServiceElement._startup_disabled` to `True` to turn this off. An
  application built before the event loop is running doesn't announce
  automatically; await `app.ready()` and then `app.startup()`.
  `NetworkServiceElement.startup()` is now a coroutine
  ([#223](https://github.com/JoelBender/BACpypes3/issues/223), [#233](https://github.com/JoelBender/BACpypes3/pull/233)).

- **I-Am-Router-To-Network answers are broadcast.** A router answers a
  Who-Is-Router-To-Network, and a request for a network it can reach, with
  a local broadcast rather than a unicast to the sender (Clause 6.4.2)
  ([#223](https://github.com/JoelBender/BACpypes3/issues/223)).

- **Proprietary objects are decoded leniently.** For proprietary object
  types (128 and above), a property value of a different datatype than
  expected, such as an `object-name` that is not a character string, is
  decoded as the datatype the device returned and a warning is logged,
  rather than raising an error. Standard object types are still strict.

- **Abort reasons follow the standard.** Applications that check the
  reason of an `AbortPDU` see these instead
  ([#237](https://github.com/JoelBender/BACpypes3/pull/237)):

  | When | Was | Now |
  | --- | --- | --- |
  | A client runs out of retries, or stops waiting for the next segment of a response | `noResponse` | `tsmTimeout` (Clause 5.4.4) |
  | The application doesn't answer a confirmed request in time | `serverTimeout` | `applicationExceededReplyTime` (Clause 5.4.5.3) |
  | A reply needs more segments than the client accepts | `apduTooLong` | `bufferOverflow` (Clause 5.4.5.3) |

  `AbortReason.noResponse` and `errors.NoResponse` are still defined but no
  longer used. A request that needs more segments than the server accepts
  is still aborted with `apduTooLong`.

  ```python
  try:
      value = await app.read_property(address, objid, "present-value")
  except AbortPDU as err:
      if err.apduAbortRejectReason == AbortReason.tsmTimeout:  # was noResponse
          ...  # the device didn't answer
  ```

- **The client is told when the application is too slow.** A server waits
  for the application to answer a confirmed request for the device's
  APDU_Timeout, then sends the client an Abort with
  `applicationExceededReplyTime` and tells the application the same.
  Previously only the application was told, and the client kept retrying
  until it gave up. `ApplicationServiceAccessPoint.applicationTimeout`
  now defaults to `None`; set it (in milliseconds) to override
  APDU_Timeout ([#237](https://github.com/JoelBender/BACpypes3/pull/237)).

- **Confirmed requests that cannot be decoded are rejected.** The server
  sends the client a Reject (`invalidTag`, `unrecognizedService` for a
  service with no decoder, or the reason a `RejectException` carries) and
  the application never sees the request (Clause 18.9). Previously an
  Abort with reason `other` went to the application and the client heard
  nothing ([#237](https://github.com/JoelBender/BACpypes3/pull/237)).

- **Segmented requests are limited.** A server receives at most
  `maxSegmentedRequests` (256) segmented requests at the same time, and
  `maxSegmentedRequestsPerPeer` (64) from any one client; the first
  segment of another is aborted with `outOfResources`. Both are attributes
  of `ApplicationServiceAccessPoint`, `None` or `0` for no limit.
  Unsegmented requests are not limited
  ([#237](https://github.com/JoelBender/BACpypes3/pull/237)).

- **Confirmed requests sent to a broadcast address are ignored**, as
  Clause 5.4.5.1 requires. Previously they were answered
  ([#237](https://github.com/JoelBender/BACpypes3/pull/237)).

- **BACnet/SC checks this device's own certificate at start-up.**
  `create_ssl_context()` and `create_ssl_context_from_pem()`, and so an
  `Application` with a secure-connect network port, raise a `ValueError`
  when the operational certificate is not directly signed by one of the
  issuer certificates (Clauses 12.56, AB.7.4.1.1). Previously such a node
  kept trying to connect to a hub that rejected it. A certificate outside
  its validity period is only a warning, the device's clock may be wrong.
  The check needs the `cryptography` extra; without it a warning says it
  was skipped ([#148](https://github.com/JoelBender/BACpypes3/issues/148)).

### Fixes

- When a BACnet/SC hub (or a direct connection peer) rejects this device's
  certificate, the connection error is the TLS alert, for example
  `SSLError: [SSL: TLSV1_ALERT_UNKNOWN_CA]`, rather than websockets'
  `InvalidMessage: did not receive a valid HTTP response`. With TLS 1.3 the
  rejection only arrives after the HTTP upgrade request is sent
  ([#148](https://github.com/JoelBender/BACpypes3/issues/148)).
- `samples/sc/sc-node.py` keeps running when reading a device's name fails,
  for example while it switches to the failover hub.
- Decoding errors from `read_property()` and `read_property_multiple()`
  identify the object, property, and array index, for example
  `analog-input,1 object-name: CharacterString minimum length 1, got 0`.
  The exception type is unchanged
  ([#42](https://github.com/JoelBender/BACpypes3/issues/42)).
- `CharacterString` and `OctetString` length errors include the class name
  and the actual length.
- `read_property_multiple()` no longer raises `AttributeError` for an object
  type that has no registered class; simple values are decoded from their
  application tags and constructed values are returned as `None`.
- An IPv4 BBMD without a network layer no longer raises `UnboundLocalError`
  when it distributes a Distribute-Broadcast-To-Network to its foreign
  devices ([#228](https://github.com/JoelBender/BACpypes3/pull/228)).
- Segmented messages follow Clause 5.4 of ASHRAE 135-2024
  ([#237](https://github.com/JoelBender/BACpypes3/pull/237)):
  - A reassembled message is limited to this device's
    Max_Segments_Accepted segments, and to that many times its
    Max_APDU_Length_Accepted octets, and is aborted with `bufferOverflow`
    beyond that. Previously a peer could make the buffer grow without
    bound.
  - A message of more than 256 segments is sent completely. Previously
    the window started over at the beginning of the message after segment
    255.
  - Every segment carries the proposed window size. The window size starts
    at 1, stays within both proposals, and changes only on a new
    SegmentAck. A proposed window size of zero is aborted with
    `windowSizeOutOfRange`.
  - A device receiving a segmented message waits four times
    APDU_Segment_Timeout for the next segment, not one.
  - A duplicate segment in the current window is discarded rather than
    answered with a negative SegmentAck, until there are too many. The
    server's negative SegmentAck carries the last sequence number received.
  - Reassembly starts only with segment zero. While waiting for the
    application, a server acks a repeated final segment again, in case the
    client lost the first ack.
  - A client that cannot receive a segmented response tells the server
    too, instead of leaving it waiting.
  - Aborts: a server no longer sends the client's Abort back to it. The
    server's Abort reaches the application with its own reason. An
    application sending a segmented response is told when the client
    aborts. A server receiving a segmented request aborts an unexpected
    PDU to the client only, since the application hasn't seen the request.
  - A client sending a segmented request treats an Error from the server
    before all of the segments are sent as unexpected and aborts.
  - A stray SegmentAck no longer cuts short a client's wait for the
    response.
  - A SegmentAck while the server waits for the application, and a
    confirmed request while it sends a segmented response, are aborted.
    Previously they raised `RuntimeError`.
  - A segment or SegmentAck that matches no transaction gets an Abort, so
    the peer stops retrying.
- A network layer message of a type BACpypes3 doesn't know, such as a
  proprietary message from another vendor, is dropped with a debug message
  instead of raising `RuntimeError`
  ([#102](https://github.com/JoelBender/BACpypes3/issues/102)).
- `NetworkCodec` decodes Who-Is-Router-To-Network, message type zero.
  Previously it passed it up as a plain `NPDU`.
