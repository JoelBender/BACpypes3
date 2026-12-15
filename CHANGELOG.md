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
