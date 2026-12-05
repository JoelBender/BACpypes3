# The BACnet priority array

Context for people and agents who query this graph. It summarizes how command
prioritization behaves in ASHRAE 135 (BACnet, Clause 19), in our own words. The
standard is the authority; read it for the exact rules.

## What it is

Some objects accept commands from several sources at once: an operator, a
supervisory controller, a schedule, a safety function. The device keeps one
slot per priority level in a property called `priority-array`, an array of 16
elements. Each slot is either `Null` (no command at that level) or a value.

- Slot 1 has the highest priority and slot 16 the lowest.
- `present-value` is the value in the lowest-numbered slot that is not `Null`.
- If every slot is `Null`, `present-value` is the `relinquish-default`.
- Writing a value to `present-value` at a priority fills that slot. Writing
  `Null` at a priority clears (relinquishes) that slot and nothing else.
- A write that names no priority is treated as priority 16.
- A slot stays filled until someone relinquishes it. A command does not expire
  unless the device or a program on it clears the slot.

So a higher-priority command hides, but does not erase, the commands beneath
it. When the higher slot is relinquished, the next non-`Null` slot takes over.

## Which objects have one

`present-value` is commandable on Analog Output, Binary Output, and
Multi-state Output objects. Analog Value, Binary Value, and Multi-state Value
objects are commandable only if the device implements `priority-array` for
them, and a few other types (lighting and channel objects, for example) are
commandable too. Input objects have no priority array; their `present-value`
is writable only while `out-of-service` is true. If an object has no
`priority-array` property, treat it as not commandable.

`relinquish-default` is a separate property on the same objects. It is the
fallback value, not a command.

## Level conventions

The standard names five levels. The rest are not assigned and are left to the
application or the site.

| Level | Name in the standard |
|---|---|
| 1 | Manual-Life Safety |
| 2 | Automatic-Life Safety |
| 5 | Critical Equipment Control |
| 6 | Minimum On/Off |
| 8 | Manual Operator |
| 16 | Lowest level; the default when a write names no priority |

Levels 3, 4, 7, and 9 through 15 have no standard meaning. Which level a
supervisory system, schedule, or optimization program writes at is a site
choice, so a held slot 12 or 14 says nothing by itself about who wrote it.

A held slot 8 is the conventional footprint of a manual override from an
operator tool. "Overridden" is also the name of a status flag
(`bacnet:StatusFlags.overridden`), which reports a local override on the
device. That is a different thing from a held priority slot; a question like
"what is overridden at priority 8" is about the slot.

## What the priority array does not tell you

- It does not say who wrote a slot. A slot number is not a person, tool, or
  controller. A device may report `value-source` and `last-command-time` on
  newer revisions of the protocol; when it does not, the scan records
  `scan:propertyNotRead` for those properties.
- It does not say when the value was written, unless the device reports it.
- A value in a slot is a command that exists, not proof of a recent write.
- `present-value` equal to `relinquish-default` does not show by itself whether
  a slot is held; read the array.

## How it appears in this graph

`bacnet:priority-array` is an RDF list of 16 nodes, in slot order. An empty
slot is `[ bacnet:null bacnet:Null ]` and a held slot carries a typed value,
for example `[ bacnet:real "12.0"^^xsd:float ]`. The position in the list is
the slot number: the first element is slot 1.

An abbreviated example (device instance replaced with a placeholder):

```turtle
<bacnet://1000/analog-output,10032>
    bacnet:present-value "12.0"^^xsd:float ;
    bacnet:relinquish-default "0.0"^^xsd:float ;
    bacnet:priority-array ( [ bacnet:null bacnet:Null ]   # 1
                            ...                           # 2 to 7: Null
                            [ bacnet:real "12.0"^^xsd:float ]   # 8
                            ...                           # 9 to 16: Null
                          ) ;
    scan:activePriority 8 ;
    scan:activePriorityName "manual-operator" .
```

`scan:activePriority` and `scan:activePriorityName` are not BACnet properties.
The scanner adds them: the lowest-numbered non-`Null` slot at scan time and its
standard name (`available` for levels the standard does not name).

## Querying a slot

SPARQL cannot cheaply return a list position, but a fixed position is just a
fixed number of `rdf:rest` steps. Slot N is N minus 1 steps, then `rdf:first`.
This query finds every point holding a command at priority 8 and does not rely
on `scan:activePriority`:

```sparql
PREFIX bacnet: <http://data.ashrae.org/bacnet/2024#>
PREFIX rdf:    <http://www.w3.org/1999/02/22-rdf-syntax-ns#>

SELECT ?name ?objId ?pv WHERE {
  ?obj bacnet:object-name ?name ;
       bacnet:object-identifier ?objId ;
       bacnet:priority-array/rdf:rest/rdf:rest/rdf:rest/rdf:rest/rdf:rest/rdf:rest/rdf:rest/rdf:first ?slot .
  FILTER NOT EXISTS { ?slot bacnet:null ?n }
  OPTIONAL { ?obj bacnet:present-value ?pv }
}
ORDER BY ?objId
```

Run against the checked-in `site_scan.ttl` with rdflib (`Graph().parse(...)`,
then `graph.query(...)`), it returns two rows:

| name | objId | pv |
|---|---|---|
| C06-0-10VDC-O | analog-output,10032 | 12.0 |
| ACTUATOR-0 | analog-output,2466 | 88.0 |

Changing the path to fifteen `rdf:rest` steps (slot 16) returns one row, an
analog value with `present-value` 67.58999633789062. Slot 1 returns no rows. The
same three objects are the ones the scanner annotated with
`scan:activePriority` 8, 8, and 16.

## Reading it live

To check a slot on the device now, read the array element by index:

```text
> read <address> analog-output,10032 priority-array[8]
```

Index 0 returns the array length (16). The BACpypes3 MCP `read_property` tool
accepts the same `priority-array[8]` form. See `text-to-sparql.md` for where
`<address>` comes from. Everything in this sample is read-only; none of the
scripts or notes here write a priority slot.
