# BACnet site scan to RDF

This sample does a read-only BACnet/IP scan (Who-Is, Who-Is-Router-To-Network,
ReadProperty, and ReadPropertyMultiple) and writes CSV tables plus an RDF Turtle
graph of each device, the objects it contains, selected properties, the networks
and routers used to reach them, and scan provenance. It never writes to a device.

The checked-in `site_scan.*` files are a sample graph you can inspect and query
without a live network.

## What is RDF

RDF represents data as triples: a subject, a predicate, and an object. Subjects
and predicates are IRIs; objects may be IRIs or literals. A set of triples is a
graph. Turtle is a compact text form of that graph. The BACnet RDF data model
used here is csml2rdf's `bacnet.ttl`, in the namespace
`http://data.ashrae.org/bacnet/2024#`. It is what bacpypes3 0.1.0 and later
write.

The following is an illustrative fragment in the same form the scanner writes
(not a dump of the checked-in sample):

```turtle
@prefix bacnet: <http://data.ashrae.org/bacnet/2024#> .
@prefix xsd:    <http://www.w3.org/2001/XMLSchema#> .

<bacnet://1000> a bacnet:Device ;
    bacnet:device-instance "1000"^^xsd:nonNegativeInteger ;
    bacnet:contains <bacnet://1000/analog-input,1> .

<bacnet://1000/analog-input,1> a bacnet:AnalogInputObject, bacnet:Object ;
    bacnet:object-identifier "analog-input,1" ;
    bacnet:object-name "Zone-Temp" ;
    bacnet:present-value "72.4"^^xsd:float ;
    bacnet:units bacnet:EngineeringUnits.degrees-fahrenheit .
```

That is one device, one analog input, and a few properties, each stored as a
triple.

## What is SHACL

SHACL validates an RDF **data graph** (your scan) against a **shapes graph**
(your rules). A **node shape** picks target nodes (for example every
`bacnet:Object`) and attaches **property shapes** with **constraints** such as
`sh:minCount`, `sh:pattern`, or a SPARQL constraint. The engine emits a **validation
report** listing focus nodes, result paths, and messages.

That fits BACnet scans well: missing descriptions and blank `object-name` strings
are easy to skim past in a spreadsheet but expensive in operations. The default
shapes in `object_basics.ttl` require a non-blank `object-name` and
`description` on every object, and `units` on analog objects.

**Beginner walkthrough** (node shapes, targets, missing versus blank, reading
reports, fixing data): `docs/shacl-walkthrough.md`.

**Quick example** from `object_basics.ttl`:

```turtle
@prefix bacnet: <http://data.ashrae.org/bacnet/2024#> .
@prefix sh:     <http://www.w3.org/ns/shacl#> .

bacnet:ObjectShape
    a sh:NodeShape ;
    sh:targetClass bacnet:Object ;
    sh:property [
        sh:path bacnet:object-name ;
        sh:minCount 1 ;
        sh:pattern "\\S" ;
        sh:message "object-name is missing or blank" ;
    ] .
```

Validate the checked-in sample (no BACnet traffic):

```bash
python completeness_report.py          # rdflib/SPARQL, no SHACL package
python completeness_report.py --shacl  # pyshifty if installed, else pyshacl
python sparql_demos.py --shacl
```

Against `site_scan.ttl`, `python completeness_report.py --shacl` reports
non-conformance: 48 focus nodes failed on `bacnet:description` (2 missing, 46
blank). Trimmed lines from that report:

```
SHACL engine: pyshacl
SHACL conforms: False
SHACL focus nodes with violations: 48
...
Focus Node: <bacnet://54545/device,54545>
Result Path: bacnet:description
Message: description is missing or blank
...
Focus Node: <bacnet://5007/analog-value,10007>
Value Node: Literal("")
Result Path: bacnet:description
```

- **Missing**: no triple for the property (the device did not return it). In
  SHACL this fails `sh:minCount`, reported as `MinCountConstraintComponent`.
- **Blank**: a triple whose value is an empty string. In SHACL this fails
  `sh:pattern`, reported as `PatternConstraintComponent`.

Non-conformance is normal on a real site. Use `--strict` with `--shacl` for CI.
The completeness CSV (`site_scan_completeness.csv`) mirrors the same checks in
columns `DescriptionStatus`, `Failed`, and `RowStatus`.

## From a supervisory controller to a graph

A BACnet building controller is one device node. The points it exposes become
object nodes linked by `bacnet:contains`. The networks and routers used to
reach it are first-class nodes in the sample's `scan:` namespace.

| On the wire | In the graph |
|---|---|
| Device instance 1000 | `<bacnet://1000>` typed `bacnet:Device` |
| Analog Input 1 on that device | `<bacnet://1000/analog-input,1>` typed `bacnet:AnalogInputObject` and `bacnet:Object`, linked with `bacnet:contains` |
| Properties (name, present value, units) | `bacnet:object-name`, `bacnet:present-value`, `bacnet:units` |
| The network and router that reach it | `scan:Network` and `scan:Router`, with `scan:onNetwork` and `scan:reachedVia` on the device |

```turtle
@prefix bacnet: <http://data.ashrae.org/bacnet/2024#> .
@prefix scan:   <urn:bacnet-site-scan:> .

<bacnet://1000> a bacnet:Device ;
    bacnet:contains <bacnet://1000/analog-input,1> ;
    scan:onNetwork <urn:bacnet-site-scan:network/1> ;
    scan:reachedVia <urn:bacnet-site-scan:router/gateway> ;
    scan:linkLayer "bacnet-ip" ;
    scan:reachable true .
```

## Notes for agents

Files in `docs/` for people and agents working with this graph:

| Doc | Purpose |
|---|---|
| `docs/shacl-walkthrough.md` | SHACL shapes, validation reports, completeness |
| `docs/priority-array.md` | BACnet priority array and how it appears in Turtle |
| `docs/text-to-sparql.md` | Question → SPARQL → live BACpypes3 read |
| `docs/NOTES.md` | Install, commands, encoding reference |

## Install and run

bacpypes3 0.1.0 or later is required (earlier PyPI releases lack the RDF
encoding used here). UDP port 47808 must be free on the scanning machine.
`--address` is the local NIC in `ip/prefix` form.

```bash
pip install "bacpypes3>=0.1.0" ifaddr rdflib
pip install pyshacl          # optional, for --shacl

cd samples/bacnet-rdf
python bacnet_site_scan.py --check-fix
python bacnet_site_scan.py --address <ip/prefix> --discover-only
python bacnet_site_scan.py --address <ip/prefix>
python completeness_report.py
python sparql_demos.py
python sparql_demos.py --shacl
```

Windows (PowerShell): use `py -3 -m venv env`, `env\Scripts\pip install ...`, and
`env\Scripts\python` with the same script names. Full install steps are in
`docs/NOTES.md`.

`--discover-only` lists devices and routers and writes nothing. Output files,
command options, and upgrading an older Turtle file are documented in
`docs/NOTES.md`.

## Further reading

- W3C RDF 1.1 Primer: https://www.w3.org/TR/rdf11-primer/
- RDF 1.1 Turtle: https://www.w3.org/TR/turtle/
- SHACL: https://www.w3.org/TR/shacl/
- SPARQL 1.1 Query Language: https://www.w3.org/TR/sparql11-query/
- rdflib documentation: https://rdflib.readthedocs.io/en/stable/
- pySHACL: https://github.com/RDFLib/pySHACL
- csml2rdf, the BACnet RDF data model (`bacnet.ttl`): https://github.com/JoelBender/csml2rdf
- BACpypes3 documentation: https://bacpypes3.readthedocs.io/
- SHACL walkthrough for this sample: `docs/shacl-walkthrough.md`
- Command options and encoding notes: `docs/NOTES.md`
