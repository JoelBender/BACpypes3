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

- **Proprietary objects are decoded leniently.** For proprietary object
  types (128 and above), a property value of a different datatype than
  expected, such as an `object-name` that is not a character string, is
  decoded as the datatype the device returned and a warning is logged,
  rather than raising an error. Standard object types are still strict.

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
