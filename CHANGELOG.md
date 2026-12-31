# Changelog

Notable changes to BACpypes3. Each release also has the full list of merged
pull requests on the [GitHub releases](https://github.com/JoelBender/BACpypes3/releases)
page.

## Unreleased

## 0.3.0 (2026-12-31)

### Behavior changes

- **Python 3.10 or later is required.** Python 3.8 and 3.9 are past their
  end of life.

- **MCP tools that return an object have it as their structured output.**
  `get_config`, `i_am`, `i_have`, `read_property`, `read_object_list`,
  `write_property` and `write_broadcast_distribution_table` give the object
  as `structuredContent` with every mcp 2.x release. Before, mcp 2.3 and
  earlier wrapped it as `{"result": ...}` and mcp 2.4 didn't. Tools that
  return a list still have it in `structuredContent["result"]`.

- **RDF dates and times follow Addendum 135-2024ct.** A complete Date is
  written as `xsd:date` and a Time without hundredths as `xsd:time`. A
  value with unspecified fields, or a Time with hundredths, is a typed
  `bacnet:datePattern` / `bacnet:timePattern` string like `"2022-11-* 1"`
  or `"15:30:05.25"`. Before, they were untyped strings. The untyped
  strings still decode.

- **Local objects start when they are added to an application.** Creating
  a local object no longer starts its `_post_init()`. `add_object()` starts
  it, so an object that is never added starts nothing. An object added
  before the event loop was running starts with the first of `ready()`,
  `startup()` or an `add_object()` in the loop, and doesn't wait for the
  link layers, so it starts even when `ready()` raises an `OSError`. A local
  Schedule is interpreted once, by its `_post_init()` after all the objects
  are added, rather than by `add_object()` and again at construction.

- **`Application.close()` stops the objects.** It calls each object's
  `_pre_delete()` and cancels the COV subscriptions to it, so trend log
  polling and schedule, event and COV subscription timers stop before the
  link layers close. The objects stay in the application.

### New features

- **`Application.from_rdflib(graph, device_iri)`** builds an application
  from an rdflib graph. The objects are the nodes the `bacnet:Device`
  node `bacnet:contains`, one of them the Device object with the vendor
  identifier. Classes are chosen like `from_json()`. The RDF decoder now
  also reads AnyAtomic and Any values (enumerations, bit strings, dates,
  tag lists), lists of them and of DateTime, integers written as
  `xsd:integer`, `xsd:unsignedInt` or `xsd:int`, and an enumeration of a
  vendor subclass given by its standard IRI, a number or a name.

- `from_json()` and `from_rdflib()` choose the `bacpypes3.local` variant
  that matches the properties of an object: `AnalogValueObjectCmd` and
  `BinaryValueObjectCmd` with a priority array, the `...IR` classes with
  the intrinsic reporting configuration, and the `...FD` classes with fault
  limits. When an object matches two variants and no class has both, the
  one that matches more properties is used and a warning says which
  behavior is missing. A class the vendor registered is used as it is.

- The local Schedule and Event Enrollment objects are registered for
  vendor 999, so `from_json()`, `from_rdflib()` and `from_args()` build
  them rather than the standard classes. A local Schedule that isn't given
  a present value takes one with the datatype of the schedule: the
  schedule default, or the first weekly or exception value that isn't
  Null. A Schedule without an Effective_Period is always in effect.

- The local intrinsic reporting objects (analog, binary and trend log) fill
  in the status properties that a configuration usually leaves out:
  Event_Enable, Acked_Transitions, Notify_Type, Event_Time_Stamps and
  Event_Detection_Enable.

- `bacpypes3.json` exports every JSON converter pair and the `JSONDict`
  type: `atomic_encode`/`atomic_decode`, `sequence_to_json`/
  `json_to_sequence`/`json_to_element_values`,
  `extendedlist_to_json_list`/`json_list_to_extendedlist`,
  `taglist_to_json_list`/`json_list_to_taglist` and
  `apdu_to_json`/`json_to_apdu`, so they no longer have to be imported from
  `bacpypes3.json.util`.

- **Local Program object.** `bacpypes3.local.program.ProgramObject`
  follows the state transitions of Figure 12-3 (Clause 12.22). Writing
  Program_Change loads, runs, halts, restarts or unloads the program, and
  Program_State, Reason_For_Halt, Description_Of_Halt and Out_Of_Service
  show where it is. A subclass is the application program: it fills in
  the `load()`, `setup()`, `run()` and `unload()` hooks, awaits with
  `waiting()` while it is waiting for something, and can `halt()` itself.
  A write while the previous request is pending, or to the read-only
  state properties, is rejected with `writeAccessDenied`.
  `samples/program-object.py` has a program that counts up in an Analog
  Value object.
- A Bit Strings page in Getting Started explains the two ways a bit string
  is written: in Python a list of the bits, in JSON and RDF a list of the
  names or positions of the bits that are set. It covers the overlap where
  a list of only 0's and 1's is always taken as the bits, mixing named and
  unnamed bits, and the length the JSON and RDF lists don't keep. The
  `BitString` class, `BitString.cast()` and the JSON and RDF bit string
  encoders and decoders have docstrings.

### Fixes

- The JSON decoder reads unnamed bit positions 0 and 1 correctly when
  they are the only bits set in a bit string.
- The JSON decoder reads a Real or Double written without a decimal point,
  like `72` for `72.0`, the way JavaScript writes a whole number. Before,
  it raised an `AssertionError`
  ([#281](https://github.com/JoelBender/BACpypes3/pull/281)).
- `from_json()` passes the property values to the class when it creates an
  object, so a local Schedule, which needs a present value when it is
  created, can be built. It also reads an application tagged Any or
  AnyAtomic value, like a schedule default; before, it raised
  `UnboundLocalError`.
- An application that `from_object_list()` (and so `from_json()` and
  `from_args()`) can't build, for example because two objects have the same
  name, is closed, so the link layers of its network ports don't stay open.
- Deleting a local object stops its event and fault algorithms, including a
  transition waiting for its time delay, a schedule's writes in progress,
  and the COV subscriptions to it.
- The RDF decoder reads an unnamed bit of a bit string.
- `Application.close()` aborts the transactions that are still running,
  including a retry waiting for the link layer. An outstanding request
  raises an `AbortPDU` with reason `other`, and so does a confirmed request
  made after `close()`, which isn't sent; an unconfirmed one isn't sent
  either. The COV subscriptions the application made stop being refreshed,
  and leaving a `change_of_value()` context doesn't send the unsubscribe.
  Before, the retries went on after the link layers were closed, each one
  logging an unhandled exception, and the request never finished; a send
  that ended after the transaction was aborted, including a reply to a
  client, raised `RuntimeError`
  ([#257](https://github.com/JoelBender/BACpypes3/issues/257)).
- A confirmed request ends with `tsmTimeout` after the configured number of
  retries when the retries can't be sent. A send that fails is logged as a
  warning, and of a request's retries only the first one that fails is.
  Before, a retry that raised an exception or had to wait for the link
  layer wasn't counted, so the request was retried forever, and each failed
  send logged an unhandled exception in a task
  ([#257](https://github.com/JoelBender/BACpypes3/issues/257)).
- A COV subscription to a local Multi-state Input, Output or Value object
  works. They report a change of Present_Value or Status_Flags, like the
  binary objects; before, they used the COV increment criteria and every
  SubscribeCOV raised `AttributeError`. A local analog object without a
  COV_Increment reports every change; before, a subscription was accepted
  and then every write to its Present_Value raised `TypeError`. A
  SubscribeCOV without a Lifetime is indefinite; before, a new
  subscription raised `TypeError` ([#250](https://github.com/JoelBender/BACpypes3/pull/250)).
- A local Schedule outside its Effective_Period keeps its Present_Value
  and checks again at the start of the next day. Before, it stopped and
  didn't start until the application was restarted, so a schedule created
  before its period, or one with a yearly period that ended, never ran.
  Writing Effective_Period or Schedule_Default interprets the schedule
  again, and a change no longer adds a timer to the ones already running
  ([#251](https://github.com/JoelBender/BACpypes3/pull/251)).
- Of special events in a local Schedule's Exception_Schedule with the same
  Event_Priority, the one with the lower array index takes precedence
  (Clause 12.24.8). Before, the last one did, a Null in one of them
  relinquished the value of the other, and the next transition of the
  first one could be missed ([#252](https://github.com/JoelBender/BACpypes3/pull/252)).
- `ArrayOf(ListOf(...))` works. Plain lists and tuples are cast to the list
  type, and an array encoded as a whole puts each list in context tag [0]
  (Clause 20.2.20); an element read by its index is a plain list. Before,
  the elements weren't cast, the boundaries between the lists were lost
  when encoding, and decoding a correctly framed array never returned
  ([#31](https://github.com/JoelBender/BACpypes3/issues/31), [#253](https://github.com/JoelBender/BACpypes3/pull/253)).
- `json_to_sequence()` decodes a tag list that starts with an application
  tag, like the values in a Weekly_Schedule or Exception_Schedule written
  by `sequence_to_json()`. Before, it raised `UnboundLocalError` ([#255](https://github.com/JoelBender/BACpypes3/pull/255)).
- `json_to_apdu()` decodes confirmed requests, which it rejected with
  "apduType expected" because their type is 0, and a SimpleAck keeps its
  service, so it can be encoded again ([#256](https://github.com/JoelBender/BACpypes3/pull/256)).
- With websockets 17, a hub that rejects the node's certificate is
  reported as the TLS alert again, for example `TLSV1_ALERT_UNKNOWN_CA`.
  websockets 17 renamed the attribute the alert was read from, so the
  connection failed with `InvalidMessage` instead.
- `from_json()` and `from_rdflib()` choose `BinaryValueObjectIR` for a
  commandable Binary Value with the intrinsic reporting configuration.
  It required Feedback_Value, which a Binary Value doesn't have, rather
  than Alarm_Value, so such an object got `BinaryValueObjectCmd` and never
  reported its alarms.
- A local Schedule that enters its Effective_Period writes its
  Present_Value to the members of List_Of_Object_Property_References even
  when the value doesn't change (Clause 12.24.4), and so does a schedule
  that is in effect when it starts. Before, only a change of Present_Value
  was written, so a referenced object could keep a value written by
  something else.
- The COV server rejects a SubscribeCOV for a new subscription that has a
  Lifetime but no Issue Confirmed Notifications, with reason
  `missingRequiredParameter` (Clause 13.14.1.1). Before, it was accepted as
  a subscription for unconfirmed notifications. A renewal like that is still
  accepted and keeps its notification mode. **This differs from Clause
  13.14.1.1 of 135-2024**, where only the presence of Issue Confirmed
  Notifications marks a re-subscription, so a renewal with only a Lifetime
  is malformed too. It is kept for clients that renew that way.
- Decoding a `SequenceOf()`, `ListOf()` or `ArrayOf()` stops at an element
  that consumes no tags, like a sequence whose elements are all optional
  and absent. Before, the element was appended again and again and the
  decode never ended. `SequenceOf(ListOf(...))` raises `TypeError`, like
  `ListOf(ListOf(...))` already did: a list of lists has no encoding that
  keeps the boundaries between them, only a BACnetARRAY of BACnetLIST does
  (Clause 20.2.20). Before, its lists were merged into one when decoding,
  and it could also decode forever.
- The RDF decoder reads an `ArrayOf(ListOf(...))`, whose elements are RDF
  lists. Before, it raised `TypeError`.
- Reading or writing an element of a local object that isn't defined as
  a property, like Present_Value, no longer looks for one with
  `inspect.getattr_static()`. The elements that are properties are known
  from the class (`_property_elements`). In a quick measurement, reading
  Present_Value took 0.75 µs instead of 4.4 µs, and writing it 2.8 µs
  instead of 6.5 µs.
- The value given when a sequence or local object is made for an element
  defined as a property with a coroutine setter goes through the setter.
  Before, the coroutine it returned was never awaited, so the value was
  lost and Python warned "coroutine ... was never awaited". An error from
  the setter is raised to the caller, like one from a plain setter.
- A router relays a network layer message of an unknown type, like a
  proprietary message from another vendor, to its destination network
  like any other NPDU (Clause 6.6.3.1), and answers one sent to it with a
  Reject-Message-To-Network with reason 3, unknown network layer message
  type (Clause 6.6.3.5). Broadcasts aren't answered, and a device that
  isn't a router still drops them. Before, they were dropped as soon as
  they were received, since 0.2.1
  ([#102](https://github.com/JoelBender/BACpypes3/issues/102)).
- A local Schedule with Write_Every_Scheduled_Action TRUE writes its
  Present_Value to the members of List_Of_Object_Property_References each
  time a time-value pair, of the weekly schedule or a special event, or the
  Schedule_Default comes into effect, even when the value doesn't change
  (Clause 12.24.25). Before, the property was ignored.
- A local Schedule entering its Effective_Period while a time-value pair is
  in effect writes the pair's value even when Present_Value already has it.
  Before, only an unchanged Schedule_Default was written that way, the
  pair's value wasn't recognized as the same.
- A bit string given an unknown bit name raises
  `ValueError: StatusFlags: unknown bit name 'bogus'` instead of the error
  from parsing it as an integer, and a negative bit position raises a
  `ValueError`. Before, a negative position set the wrong bit or raised
  an `IndexError`. Decoding a bit string from RDF does the same, before an
  unknown name raised a `KeyError` and a negative position was dropped.

## 0.2.2 (2026-12-19)

### New features

- **ReadRange server.** ReadRange requests are served for BACnetLIST
  properties, and for lists that are elements of an array, by position,
  by sequence number and by time. Log buffers (Trend Log, Trend Log
  Multiple and Event Log) number their records from Total_Record_Count,
  wrapping from 4294967295 back to 1. The response is trimmed to what the
  client accepts and sets the more-items flag. Before, the service was
  listed in Protocol_Services_Supported but raised `NotImplementedError`.
  `samples/read-range-server.py` serves a Trend Log with a filled-in
  buffer, and `samples/read-range-console.py` reads it
  ([#171](https://github.com/JoelBender/BACpypes3/issues/171),
  [#215](https://github.com/JoelBender/BACpypes3/pull/215)).

- **Trend Log recording.** `bacpypes3.local.trendlog.TrendLogObject`
  records a local or remote object property by polling, by COV or when
  triggered, with the Enable flag, the Start_Time/Stop_Time window,
  Stop_When_Full, and purging by writing Record_Count = 0. A remote COV
  source that stops sending notifications puts the log in FAULT.
  `TrendLogObjectIR` adds BUFFER_READY intrinsic reporting. The records
  are kept in a store from `bacpypes3.local.logbuffer`: `ListLogBuffer`
  in memory (the default) or `SQLiteLogBuffer`, which keeps the records
  and counters so a log carries on after a restart. Trend Log Multiple
  objects don't record yet. `samples/trend-log-server.py` and
  `samples/trend-log-sqlite.py` show both stores
  ([#171](https://github.com/JoelBender/BACpypes3/issues/171),
  [#236](https://github.com/JoelBender/BACpypes3/pull/236)).

- `change_of_value()` takes a `refresh` interval in seconds to renew the
  subscription on a fixed schedule, and leaving the context cancels a
  renewal in progress
  ([#236](https://github.com/JoelBender/BACpypes3/pull/236)).

- `Application.delete_object()` calls the object's `_pre_delete()`, so a
  local object can stop its timers and release resources
  ([#236](https://github.com/JoelBender/BACpypes3/pull/236)).

### Fixes

- A `Choice` shows which choice is made and its value, for example
  `<PriorityValue(real) 72.5>` when the console reads a priority array,
  rather than `<bacpypes3.basetypes.PriorityValue object at 0x...>`
  ([#115](https://github.com/JoelBender/BACpypes3/issues/115)).
- A `Recipient` address (any `DeviceAddress`) can be a remote station like
  `Address("5:6.7.8.9")`, a local or remote broadcast, or a
  `(network number, MAC address)` pair; before, only IPv4 and IPv6
  addresses, strings and bytes were accepted. A MAC address given as bytes
  is on the local network, so event notifications to it go to a local
  station rather than `RemoteStation(None, …)`
  ([#25](https://github.com/JoelBender/BACpypes3/issues/25)).
- `read_range()` no longer fails when `range_params` is `None`, and
  casts the elements of an array of lists with the list type
  ([#215](https://github.com/JoelBender/BACpypes3/pull/215)).
- Building a `Sequence` is faster: which elements are properties is found
  once for each class instead of with `inspect.getattr_static()` for each
  unset element of each instance. Decoding a 50-object
  ReadPropertyMultiple-ACK takes about 27% less time and building a local
  Analog Value object about 80% less. Patch by jellevictoor
  ([#179](https://github.com/JoelBender/BACpypes3/issues/179)).
- A network layer message of a type BACpypes3 doesn't know, such as a
  proprietary message from another vendor, is dropped with a debug message
  instead of raising `RuntimeError`
  ([#102](https://github.com/JoelBender/BACpypes3/issues/102)).
- Event notifications go to a Notification Class destination on the days
  of the week in its Valid_Days. The check always used Thursday's bit, so a
  destination that included Thursday got notifications every day and one
  that didn't got none.
- `NetworkCodec` decodes Who-Is-Router-To-Network, message type zero.
  Previously it passed it up as a plain `NPDU`.
- `who_is()` to an IPv4 directed broadcast, like `whois 10.0.1.255` in
  the console, returns the I-Am's of the devices on the subnet instead of
  "No response(s)". The address is treated as a broadcast when it is
  255.255.255.255, is given with its subnet (`10.0.1.255/24`), or is the
  broadcast address of a local link layer's subnet or, with the `ifaddr`
  extra, of one of the host's subnets
  ([#48](https://github.com/JoelBender/BACpypes3/issues/48)).
- `Application.from_json()` and `from_args()` with a custom vendor
  identifier build a working device and network ports. When the vendor
  hasn't registered a class for a type, they use the `bacpypes3.local`
  one before the standard class. Before, a network port got the standard
  class, which has no link layer, so the application silently had no
  network, and `from_args()` raised `AttributeError`. `add_object()` now
  warns about a network port that can't have a link layer
  ([#98](https://github.com/JoelBender/BACpypes3/issues/98)).
- `from_json()` accepts the object type of a proprietary object by name or
  number, in the object identifier (`"custom_object,12"`, `"128,12"`) and
  in `object-type` (`"custom_object"`, `"128"`, `128`), as long as the two
  agree. Proprietary object identifiers use the vendor's object type names.
  The JSON decoder accepts a number for any enumerated value
  ([#98](https://github.com/JoelBender/BACpypes3/issues/98)).
- Foreign device registration (IPv4 and IPv6) only takes the first
  BVLC-Result from the BBMD after each Register-Foreign-Device request as
  its reply. Before, a duplicate or late acknowledgement started extra
  renewal and retry timers, so the device sent registration requests faster
  and faster. After a NAK, later acknowledgements were ignored and the
  device retried every 5 seconds without ever registering. A BVLC-Result
  for some other request, or from another station, could mark the
  registration as failed. A Distribute-Broadcast-To-Network NAK now starts a
  new registration right away. When a registration expires (TTL + 30
  seconds without an acknowledgement) the device keeps trying to register.
  Before, it stopped until the application called `register()` again.

## 0.2.1 (2026-12-18)

### Behavior changes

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
- `Integer` values outside the 32-bit range are encoded in full instead of
  being cut to their low 32 bits, so they decode to the same value
  ([#238](https://github.com/JoelBender/BACpypes3/pull/238)).
- `Date` accepts the year 1900 in a full-year tuple, and rejects a year
  after 2154, or a tuple year that is neither a full year nor the year
  octet, when it is created. Previously 2155 was read as the unspecified
  year and the others failed later in `encode()`
  ([#239](https://github.com/JoelBender/BACpypes3/pull/239)).

## 0.2.0 (2026-12-15)

### New features

- **BACnet/SC.** Secure-connect network ports: a node connects to a
  primary hub and fails over to a failover hub, and can make direct
  connections to other nodes. An application can also be the hub, and a
  router can join a secure-connect network to IP networks. The TLS
  credentials come from the network port's File objects or from the
  settings, and the certificates can be replaced in place with
  GENERATE_CSR_FILE, VALIDATE_CHANGES, ACTIVATE_CHANGES (also through
  ReinitializeDevice) and DISCARD_CHANGES (Clause 12.56). It needs the
  `websockets` extra, and `cryptography` for the certificate functions.
  `samples/sc/README.md` walks through a hub, nodes, routers, a failover
  hub and direct connections ([#231](https://github.com/JoelBender/BACpypes3/pull/231)).

- **File services.** AtomicReadFile and AtomicWriteFile are served for
  local File objects (`LocalStreamAccessFileObject`,
  `LocalRecordAccessFileObject`), and `read_stream()`, `write_stream()`,
  `read_record()` and `write_record()` read and write files on other
  devices ([#231](https://github.com/JoelBender/BACpypes3/pull/231)).

- **Socket bind retries.** New settings `reuse_port` (`False`),
  `endpoint_retry_interval` (1.0 seconds) and `endpoint_retry_count` (0,
  keep trying), also as `BACPYPES_REUSE_PORT`,
  `BACPYPES_ENDPOINT_RETRY_INTERVAL` and `BACPYPES_ENDPOINT_RETRY_COUNT`
  and the `--reuse-port`, `--endpoint-retry-interval` and
  `--endpoint-retry-count` options. `await app.ready()` waits for the link
  layer sockets and raises the `OSError` when binding gives up.
  `samples/endpoint-retry.py` shows backing off and rebuilding the
  application ([#214](https://github.com/JoelBender/BACpypes3/pull/214)).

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

- **`DeviceInfoCache.update_device_info()` is a coroutine.** The
  application service access point awaits it when it learns that a client
  accepts segmented responses, so a cache that keeps its records
  elsewhere, like the redis one in `samples/custom-device-cache.py`, can
  override it and store the change. Code that calls or overrides it needs
  `await` and `async def` ([#21](https://github.com/JoelBender/BACpypes3/issues/21), [#217](https://github.com/JoelBender/BACpypes3/pull/217)).

- **The IPv4 unicast socket is exclusive.** Unless `reuse_port` is set,
  binding a port that another process holds is an error, which
  `app.ready()` raises, rather than silently sharing unicast traffic with
  that process. The broadcast socket is still shared ([#214](https://github.com/JoelBender/BACpypes3/pull/214)).

### Fixes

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
- Transactions use the application's device object for the APDU size,
  segmentation and segment count, whatever order the stack is built in.
  Previously they could use the defaults (1024 octets, no segmentation)
  while I-Am advertised the device object's values ([#7](https://github.com/JoelBender/BACpypes3/issues/7), [#216](https://github.com/JoelBender/BACpypes3/pull/216)).
- `Application.request()` no longer spins at 100% CPU when all 256 invoke
  IDs to a destination are in use; the request fails with an `AbortPDU`
  with reason `outOfResources` ([#221](https://github.com/JoelBender/BACpypes3/issues/221), [#224](https://github.com/JoelBender/BACpypes3/pull/224)).
- A client request that times out is retried and then aborted. Previously
  the timeout handler cancelled itself, so the request was never retried
  and never aborted ([#222](https://github.com/JoelBender/BACpypes3/issues/222), [#225](https://github.com/JoelBender/BACpypes3/pull/225)).
- ReadPropertyMultiple answers `unknown-object` for `all`, `required` and
  `optional` on an object that doesn't exist, instead of raising
  `AttributeError` ([#219](https://github.com/JoelBender/BACpypes3/issues/219), [#229](https://github.com/JoelBender/BACpypes3/pull/229)).
- Commandable local objects can be created without a `presentValue`, so
  `Application.from_json()` can build them ([#220](https://github.com/JoelBender/BACpypes3/issues/220), [#230](https://github.com/JoelBender/BACpypes3/pull/230)).
- `BDTEntry.address` keeps the port of an entry with a broadcast mask, so
  a BBMD forwards broadcasts to a peer on a port other than 47808
  ([#227](https://github.com/JoelBender/BACpypes3/pull/227)).
- `NormalApplication` passes `bind_socket` on to its link layer
  ([#157](https://github.com/JoelBender/BACpypes3/issues/157), [#214](https://github.com/JoelBender/BACpypes3/pull/214)).
- An IPv6 foreign device no longer raises `NameError` for a broadcast sent
  while it is registering ([#232](https://github.com/JoelBender/BACpypes3/pull/232)).
- Decoding an `AnyAtomic` bit string from RDF no longer raises `TypeError`
  ([#234](https://github.com/JoelBender/BACpypes3/pull/234)).
- A SubscribeCOV renewal updates whether the notifications are confirmed
  ([#209](https://github.com/JoelBender/BACpypes3/pull/209)).
- Schedules unwrap `AnyAtomic` Null values ([#211](https://github.com/JoelBender/BACpypes3/pull/211)).
