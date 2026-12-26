# From a question to SPARQL to a live read

`site_scan.ttl` is a snapshot. It is good at answering "which point is it" and
poor at answering "what is it doing now". The BACpypes3 console and MCP tools
are the reverse: they read live values but do not know which point you mean.
This note shows how to use the two together, and which fields in the graph tell
a reader exactly what to pass to a read.

The query and table below were run with rdflib against the checked-in
`site_scan.ttl`, and the identifiers are the ones in that file. Object names
such as `C06-0-10VDC-O` and `ACTUATOR-0` are the real `bacnet:object-name`
values. Device instance `5007`, object identifiers `analog-output,10032` and
`analog-output,2466`, MS/TP address `2000:7`, and network `2000` also match the
sample. The router IP address is shown as `<ip>`.

## What to carry from the graph to a read

| In the graph | Example | Use |
|---|---|---|
| `bacnet:device-instance` | `5007` | Identity of the device. Use it to confirm you reached the right one. |
| `bacnet:object-identifier` | `"analog-output,10032"` | The object argument of a read. It is already in the `<type>,<instance>` form BACpypes3 takes. |
| `scan:address` | `"2000:7"` | The address argument, as the scanner used it: an IP address on the local network, or `<network>:<mac>` behind a router. |
| `scan:onNetwork`, `scan:linkLayer` | network 2000, `bacnet-mstp` | Where the device sits. For diagnosis when a read fails. |
| `scan:reachedVia` | the router node | The router the scanner went through. Absent for devices on the local network. It is not an argument to a read; BACpypes3 finds the route from the network number. |
| `scan:readAt` | `2026-11-10T15:09:59+00:00` | When the snapshot was taken. Every value in the rows is as of this time. |

Addresses are the weakest link. They can change after a DHCP lease or an MS/TP
renumbering, while the device instance stays put. So the rule is to look up the
instance live, compare, and only then read.

## Example

The question: which outputs are being held at priority 8, and what are they
reading now?

The graph can answer the first half. A text-to-SPARQL step needs the prefixes,
the predicate names (the Turtle itself and the seven queries in
`sparql_demos.py` are good prompt material), and the rule that an array is an
RDF list whose position is the slot number (see `priority-array.md`). The query:

```sparql
PREFIX bacnet: <http://data.ashrae.org/bacnet/2024#>
PREFIX rdf:    <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
PREFIX scan:   <urn:bacnet-site-scan:>

SELECT ?devInst ?objId ?name ?addr ?net ?via ?readAt ?pv WHERE {
  ?dev a bacnet:Device ;
       bacnet:device-instance ?devInst ;
       bacnet:contains ?obj ;
       scan:address ?addr ;
       scan:onNetwork ?net ;
       scan:readAt ?readAt .
  OPTIONAL { ?dev scan:reachedVia ?via }
  ?obj bacnet:object-name ?name ;
       bacnet:object-identifier ?objId ;
       bacnet:priority-array/rdf:rest/rdf:rest/rdf:rest/rdf:rest/rdf:rest/rdf:rest/rdf:rest/rdf:first ?slot .
  FILTER NOT EXISTS { ?slot bacnet:null ?n }
  OPTIONAL { ?obj bacnet:present-value ?pv }
}
ORDER BY ?devInst ?objId
```

```python
from rdflib import Graph

graph = Graph().parse("site_scan.ttl", format="turtle")
for row in graph.query(QUERY):
    print(row.devInst, row.objId, row.addr, row.pv)
```

It returns two rows:

| devInst | objId | name | addr | net | via | readAt | pv |
|---|---|---|---|---|---|---|---|
| 5007 | analog-output,10032 | C06-0-10VDC-O | 2000:7 | network/2000 | router/`<ip>` | 2026-11-10T15:09:59+00:00 | 12.0 |
| 5007 | analog-output,2466 | ACTUATOR-0 | 2000:7 | network/2000 | router/`<ip>` | 2026-11-10T15:09:59+00:00 | 88.0 |

Both objects are on one device, on MS/TP network 2000 at station 7, behind a
router. The graph says that, and the agent can show these rows as its evidence.

## The live half

First confirm the device instance still answers where the graph says it does.
With the BACpypes3 MCP tools:

```python
who_is(low_limit=5007)                          # one device: instance 5007
# expect an I-Am whose pdu-source is "2000:7"; if it is not, use the new address
read_property("2000:7", "device,5007", "object-name")
```

Then read what the question asked for:

```python
read_property("2000:7", "analog-output,10032", "present-value")
read_property("2000:7", "analog-output,10032", "priority-array[8]")
```

The same two reads in the BACpypes3 console:

```text
> read 2000:7 analog-output,10032 present-value
> read 2000:7 analog-output,10032 priority-array[8]
```

If the first read times out, the scan data can still help diagnose it: ask the
router for the network with `who_is_router_to_network(network=2000)`, and check
`scan:linkLayer` and `scan:reachable` for that device in the graph.

An answer to the user should give the live value, the slot that is held, and
the `scan:readAt` time of the snapshot it started from, and say if they differ.
Present value on an output is the lowest-numbered held slot, so slot 8 and
present value can differ if a higher-priority slot has since been filled.

These calls only read. Nothing in this sample writes to a device, and an agent
that follows this note should not write without an explicit instruction from
the operator.

## Limits

- The graph does not say who wrote a slot. See `priority-array.md`.
- Point names are free text. Match on `bacnet:object-identifier` plus the
  device instance, not on a name.
- A device the scan never discovered has no triples to match. For devices it
  did discover, `scan:propertyNotRead` lists the properties it could not read.
