# Notes for the BACnet-to-RDF sample

Day-to-day use is in `README.md`. This file covers install details, output
files, command options, the RDF encoding used by bacpypes3 0.1.0, and changes
that could go upstream.

The BACnet RDF data model used throughout is csml2rdf's `bacnet.ttl`
(namespace `http://data.ashrae.org/bacnet/2024#`). For agent context, see
`priority-array.md` and `text-to-sparql.md` in this directory.

## Install

The RDF encoding used here needs the fixes in
[BACpypes3 #181](https://github.com/JoelBender/BACpypes3/pull/181),
[#183](https://github.com/JoelBender/BACpypes3/pull/183), and
[#193](https://github.com/JoelBender/BACpypes3/pull/193). Those shipped in
**bacpypes3 0.1.0** on PyPI (2026-11-17), along with Protocol Revision 31.

```bash
pip install "bacpypes3>=0.1.0" ifaddr rdflib
```

Linux / macOS from a fresh virtual environment:

```bash
python3 -m venv env
env/bin/pip install "bacpypes3>=0.1.0" ifaddr rdflib
env/bin/python bacnet_site_scan.py --check-fix
```

Windows (PowerShell):

```powershell
py -3.14 -m venv env
env\Scripts\pip install "bacpypes3>=0.1.0" ifaddr rdflib
env\Scripts\python bacnet_site_scan.py --check-fix
```

`--check-fix` prints whether the #181 / #183 RDF fixes are present, and exits
0 only if they are. Every scan prints the same lines at the start, including
whether the #193 class chain is present. `pip show bacpypes3` should report
0.1.0 or later. PyPI 0.0.110 (2026-09-24) predates the fixes; do not use it
for this sample.

The scanner still unwraps AnyAtomic itself as a fallback, so object
present-values stay clean on older builds, but Schedule and Trend Log objects
need #183 (included in 0.1.0).

You do not need to clone BACpypes3 just to get the library. Optional extras:
`pyshacl` (or `pyshifty`) for `--shacl`.

## Related samples

This directory is a fuller site-scan toolkit (CSV, Turtle, topology,
completeness report, SPARQL demos). For smaller examples already in 0.1.0, see
`samples/discover-devices-rdf.py` (Who-Is to Device nodes in Turtle) and
`samples/discover-objects-rdf.py` (per-device object discovery to Turtle).

## Running a scan

Run the scripts from this directory (`samples/bacnet-rdf`). Defaults such as
`site_scan.ttl` are resolved relative to the script file, so they also work
if you invoke the scripts from the repo root.

UDP port 47808 must be free on the scanning machine (close YABE, Workbench,
and similar tools first). `--address` is the local NIC in `ip/prefix` form.

```bash
cd samples/bacnet-rdf
python bacnet_site_scan.py --check-fix
python bacnet_site_scan.py --address <ip/prefix> --discover-only
python bacnet_site_scan.py --address <ip/prefix>
python completeness_report.py
python sparql_demos.py
python sparql_demos.py --shacl
python sparql_demos.py --csml bacnet.ttl      # csml2rdf data model shapes
python upgrade_ttl_2024.py --ttl old.ttl --out old_2024.ttl
python test_completeness_report.py
```

`--discover-only` lists devices and routers and writes nothing. Each run
overwrites the last scan unless you pass `--stamp` (timestamped copies) or
`--out-dir`. After writing, the scanner re-reads its files and exits 0 on
PASS or 2 on FAIL (`--no-validate` skips this). The script prints a wall-clock
elapsed time when it finishes.

The Command column in the object CSV reports what the priority array shows
(`P8 manual-operator`, `relinquished`, and similar). That is not writer
identity; writer identity needs `value-source` (protocol revision 21+).

## Files

| File | What it is |
|---|---|
| `bacnet_site_scan.py` | Read-only BACnet/IP scanner; writes the CSV, Turtle, and topology files |
| `completeness_report.py` | Offline name/description/units completeness report from a Turtle file |
| `sparql_demos.py` | Seven read-only SPARQL demos against a saved Turtle file |
| `upgrade_ttl_2024.py` | Rewrite an older Turtle file to the `bacnet/2024#` encoding used in bacpypes3 0.1.0 |
| `test_completeness_report.py` | Fixture tests for the completeness report |
| `object_basics.ttl` | Default SHACL/SPARQL requirements (non-blank name and description; units on analog objects) |
| `object_basics_strict.ttl` | Example shapes with minimum name and description lengths |
| `site_scan.csv` | Sample scan: one row per object |
| `site_scan_devices.csv` | Sample scan: one row per device |
| `site_scan.ttl` | Sample scan as RDF Turtle |
| `site_scan_topology.csv` | Sample routers, networks, and device placement |
| `site_scan_completeness.csv` | Completeness report for the sample Turtle file |

## Outputs

| File | Contents |
|---|---|
| `site_scan.csv` | One row per object: name, description, present value, units, status flags, the live 16-slot priority array (P1-P16), relinquish default, active priority, and a Command note |
| `site_scan_devices.csv` | One row per device: vendor, model, firmware, segmentation, services, and which properties were not present |
| `site_scan.ttl` | RDF Turtle of the same data in the `bacnet/2024#` namespace, with the `rdf:type` class chain on every object, network layout (`scan:linkLayer`, reachability, routers), reference links, and scan provenance |
| `site_scan_topology.csv` | Routers, networks, and which device sits where |
| `site_scan_completeness.csv` | Per-object completeness report (see below) |

## Completeness report

`completeness_report.py` reads a saved Turtle file (no BACnet traffic) and
writes one row per object:

| Column | Meaning |
|---|---|
| DeviceID, ObjType, ObjInst, ObjectIdentifier | Which object |
| Name, Description, Units | Value as scanned (Units is empty when the check does not apply) |
| NameStatus, DescriptionStatus, UnitsStatus | `pass`, `blank`, `missing`, `too-short`, `no-match`, or `n/a` |
| Failed | Semicolon-separated `property:status` that did not pass; empty if complete |
| RowStatus | `complete` or `partial` |

`blank` means the property is present but empty or whitespace. `missing` means
the triple is not in the graph (the device did not return it). Those are
different problems.

```bash
python completeness_report.py --partial-only
python completeness_report.py --complete-only
python completeness_report.py --search Priority
python completeness_report.py --shapes object_basics_strict.ttl
python completeness_report.py --shacl
```

Default requirements live in `object_basics.ttl` (non-blank object-name and
description; units on analog objects). Pass `--shapes` to use another Turtle
file without editing code. `object_basics_strict.ttl` is a labeled example
with minimum lengths (name at least 12 characters, description at least 24).

The default report path is pure rdflib/SPARQL and needs no SHACL library.
`--shacl` is optional: it uses pyshifty when that package is installed
(usually faster), otherwise pyshacl. Both are optional. The report exits 0
even when the graph does not conform, since that is normal on a real site;
add `--strict` with `--shacl` to exit 1 instead (for CI). Older scans that
lack `rdf:type bacnet:Object` still validate: the report types anything a
device `bacnet:contains` before checking, and the shapes file also has a
SHACL-AF rule for engines that support it.

`python test_completeness_report.py` runs the fixture tests, including a
synthetic blank description. Nothing is written to a live device.

## Speed and large-site use

The scanner is read-only. Stay polite on real networks, especially MS/TP:

| Option | Default | Notes |
|---|---|---|
| `--device-concurrency` | 1 | How many devices to read at once. Leave at 1 when devices share an MS/TP trunk. |
| `--object-concurrency` | 1 | Parallel object reads on one device. Leave at 1 on MS/TP. |
| `--timeout` | 10 | Seconds for a property read before it is skipped and recorded as not read. |
| `--rpm-chunk` | auto | Properties per ReadPropertyMultiple. Auto is 16 on BACnet/IP and 8 on MS/TP. |
| `--pace` | 0 | Optional delay in seconds after each read. Use a small value (for example `0.05`) to ease a busy trunk. |
| `--probe-unknown-priority-array` | off | Also read priority-array on objects of a proprietary type with no registered class, to find commandable ones. Adds one read per such object. |

Start a new site with `--discover-only`, then a full scan at the defaults.
Raise concurrency only for BACnet/IP devices that are not behind a shared
MS/TP link.

The completeness report's default engine is the faster path for a large
Turtle file. Add `--shacl` only when you also want a SHACL engine report.

## SPARQL demos

`sparql_demos.py` runs seven read-only queries against the saved Turtle
(inventory, commandable objects, active slots, references and provenance,
non-standard terms, objects per class from `rdf:type` with no reasoner, and
the device clock / object identifiers as csml2rdf strings). The queries use
`PREFIX bacnet: <http://data.ashrae.org/bacnet/2024#>`; an older scan in
`http://data.ashrae.org/bacnet/` is moved to 2024# in memory on load. See
the comments in that file for real returns and what a row does and does not
mean. `--csml bacnet.ttl` also validates against the csml2rdf RDF data model
shapes (download `bacnet.ttl` from
[JoelBender/csml2rdf](https://github.com/JoelBender/csml2rdf)).

To rewrite an older Turtle file the way bacpypes3 0.1.0 writes the #193
encoding:

```bash
python upgrade_ttl_2024.py --ttl old_scan.ttl --out old_scan_2024.ttl
```

## What the RDF fixes change

bacpypes3 0.0.110 and earlier from PyPI has two bugs in `bacpypes3.rdf`'s
`ObjectProxy`, the code that writes the Turtle:

| Property | bacpypes3 0.0.110 and earlier | With the fix (0.1.0) |
|---|---|---|
| `priority-array`, `state-text` (any ArrayOf / ListOf) | Python text: `"[<bacpypes3.basetypes.PriorityValue object at 0x...>, ...]"`, `"['Off', 'On']"` | Real RDF lists: 16 slots, `[ bacnet:real "12.0"^^xsd:float ]`, empty slots `[ bacnet:null bacnet:Null ]` |
| `status-flags` with any bit set (overridden, fault, ...) | `AttributeError: 'BACnetGraph' object has no attribute 'add'` | `( bacnet:StatusFlags.fault bacnet:StatusFlags.overridden )` |

#183 also encodes "any value" properties such as `schedule-default` and
`relinquish-default` (when read as AnyAtomic), trend-log `any-value` records,
and `PropertyValue` values as real RDF instead of Python text.

## BACpypes3 #193: csml2rdf alignment (merged)

[BACpypes3 #193](https://github.com/JoelBender/BACpypes3/pull/193) was
squash-merged into upstream `main` on 2026-11-11 at 8:55 AM CT as
[`0af7992`](https://github.com/JoelBender/BACpypes3/commit/0af7992192d5ae46bb953c65262273fbcba08df5).
It lines the RDF output up with the csml2rdf RDF data model
([JoelBender/csml2rdf `bacnet.ttl`](https://github.com/JoelBender/csml2rdf/blob/main/bacnet.ttl)).
It changes only the RDF output:

| | Before (`main`, 0.0.110) | With #193 (now in 0.1.0) |
|---|---|---|
| Namespace | `http://data.ashrae.org/bacnet/` | `http://data.ashrae.org/bacnet/2024#` |
| Object typing | none (this sample added `bacnet:Object`) | every class in the chain: `bacnet:AnalogInputObject` + `bacnet:Object`; `bacnet:ProprietaryObject` + `bacnet:Object` for object types with no standard class; a vendor class passed to `create_object(oid, object_class)` gives e.g. `ProprietaryAnalogInputObject` → `AnalogInputObject` → `Object` |
| Class names | n/a | csml2rdf names in RDF only: `MultistateValueObject`, `BitstringValueObject`, `CharacterstringValueObject`, `OctetstringValueObject`, `DatetimeValueObject`. The Python classes keep `MultiStateValueObject` etc. |
| `object-identifier` | `"analog-input,1"^^bacnet:objectIdentifier` | plain string `"analog-input,1"`, always `type,instance` (`"128,5"` for an unnamed proprietary type) |
| `local-date` / Date | `"1970-02-23"^^xsd:date` | `"1970-02-23 1"` (`YYYY-MM-DD D`, D = day of week, 1 = Monday; `*` for unspecified fields) |
| `local-time` / Time | `"18:37:29.850000"^^xsd:time` | `"18:37:29.85"` (`HH:MM:SS.hh`; `"*:*:*.*"` for a wildcard time) |
| DateTime | `xsd:dateTime` | unchanged |

Queries work without an RDFS reasoner: `?o a bacnet:Object` and
`?o a bacnet:AnalogInputObject` both match directly. The decoders still read
the older typed literals.

Later builds follow Addendum 135-2024ct (YY.1.11 - YY.1.14) for dates and
times: a complete Date is `"1970-02-23"^^xsd:date`, a Time without
hundredths is `"18:37:29"^^xsd:time`, and a value with unspecified fields
or hundredths is a typed pattern string, `"*-12-25 *"^^bacnet:datePattern`
or `"18:37:29.85"^^bacnet:timePattern`. The untyped #193 strings still
decode. Vendor-aware proprietary class lookup is planned
as a separate PR.

Install bacpypes3 0.1.0 or later (see above). `--check-fix` prints
`#193 class chain present` when the merged encoding is installed.

The scripts here still work with older builds. `bacnet_site_scan.py` takes the
namespace from the installed bacpypes3 and only adds `bacnet:Object` when
the library did not. `sparql_demos.py` and `completeness_report.py` use the
2024# namespace and move an older scan's terms to 2024# in memory when they
load it.

The checked-in `site_scan.ttl` started as a 2026-11-10 bench scan and was
re-encoded with the #193 / `main` encoders: 1499 triples moved to 2024#,
74 literals re-encoded (72 object identifiers, one local-date, one
local-time), and 72 class triples added (2863 to 2935 triples). Re-running
`upgrade_ttl_2024.py` against merged `main` (`0af7992`) on 2026-11-11
confirmed the file already matches that encoding (2935 triples in and out,
0 renamed, 0 re-encoded, 0 types added) and was written again in place so
the sample data was produced with the released code. The object / device /
topology CSVs are the original 2026-11-10 live scan (no new BACnet traffic);
the completeness CSV was regenerated from the Turtle. On 2026-11-17 the three
`bacnet:device-instance` literals were retagged from compact `xsd:integer`
to `xsd:nonNegativeInteger`, matching bacpypes3 0.1.0; that is an offline
encoding refresh, not a new live scan.

### csml2rdf SHACL result for this scan

`python sparql_demos.py --csml bacnet.ttl` re-run 2026-11-11 against
merged BACpypes3 `main` (`0af7992`) and csml2rdf `main` `bacnet.ttl`
(`ed3351d`, pyshacl 0.40.2; bacnet.ttl merged into the data so enumeration
classes resolve): 146 results on scan nodes, none of them a datatype
result. All 72 object identifiers and the local-date / local-time strings
pass their datatypes, and only one fails a pattern (instance 0, below).

| Count | Constraint | Path | Why |
|---:|---|---|---|
| 72 | MinCount | `property-list` | the scanner does not read `property-list` |
| 9 | MinCount | `number-of-states` | not in the scanner's object property list |
| 9 | MinCount | `current-command-priority` | a protocol-revision 9 device answered unknown-property |
| 7 | MinCount | `polarity` | not read |
| 36 | MinCount | file-object properties (6 x 6) | file objects are not read in detail |
| 3 | MinCount | `object-list` | stored as `bacnet:contains`, not read as a list |
| 3 | MinCount | `out-of-service` | not in the scan for those objects |
| 3 | MinCount | network-port `protocol-level`, `changes-pending`, `network-type` | not read |
| 2 | Class | `reliability` | proprietary value `Reliability.74` is not in `bacnet.ttl` |
| 1 | Class | `time-of-device-restart` | the TimeStamp blank node has no `rdf:type` |
| 1 | Pattern | `object-identifier` | `device,0`, see below |

**Instance 0.** csml2rdf's published `bacnet.ttl` still uses
`^[A-Za-z0-9-]+,[1-9][0-9]*$`. Instance 0 is legal in BACnet (routers
often use device 0) and #193 writes `"device,0"`, but `[1-9]` rejects it.
On #193 (comment 5, 2026-11-11 8:54 AM CT) Joel agreed that
`(0|[1-9][0-9]*)` would keep the pattern strict enough (Clause Y.20.2, no
leading zeros) and said he fixed csml2rdf. That fix is
[JoelBender/csml2rdf@1a7b9ba](https://github.com/JoelBender/csml2rdf/commit/1a7b9ba5c3585b31adf5b3dd04a2015c20c58ffb)
("fix: object identifier allows instance 0", 8:29 AM CT): the generator
and test fixtures now use `^[A-Za-z0-9-]+,(0|[1-9][0-9]*)$`. The published
`bacnet.ttl` on csml2rdf `main` was not regenerated in that commit (or in
the follow-up `ed3351d`), so it still has the old pattern 159 times.
`python sparql_demos.py --csml bacnet.ttl` against current `bacnet.ttl`
therefore still reports one `PatternConstraintComponent` on `device,0`.
Once `bacnet.ttl` is regenerated from the updated generator, that result
should go away. The encoder cannot work around a stale shape file.

### Protocol revision 31 status

Protocol Revision 31 shipped in **bacpypes3 0.1.0** (GitHub release
[Protocol Revision 31 and RDF](https://github.com/JoelBender/BACpypes3/releases/tag/v0.1.0),
2026-11-17; PyPI `bacpypes3==0.1.0`). The `protocol-revision-31` work was
merged into `main` as part of that release, along with the RDF fixes in
#181, #183, and #193.

Among the rev-31 follow-ups: the test fix offered on #193 (`rsplit("#")` and
`endswith("#signing-key-1")` instead of assuming a `/` namespace) and the
rename of `TimeStamp.as_dateTime()` / `.dateTime` to `as_datetime()` /
`.datetime`. This sample does not call those TimeStamp methods. A fresh
scan with 0.1.0 also types `device-instance` as `xsd:nonNegativeInteger`,
encodes WeekNDay as a `bacnet:weekNDay` `"month,week,day"` literal, and
writes `PropertyValue` with `bacnet:property-value` rather than
`bacnet:value`.

The checked-in `site_scan.ttl` was refreshed offline on 2026-11-17 so the
three `bacnet:device-instance` literals use `xsd:nonNegativeInteger`, as
0.1.0 writes them. This bench graph has no WeekNDay values and no
`PropertyValue` / `bacnet:property-value` terms, so those 0.1.0 encodings
did not apply. A new live scan would also refresh present values and
timestamps; the object / device / topology CSVs were left as the
2026-11-10 capture. `upgrade_ttl_2024.py` now also retags
`device-instance`. Vendor-aware proprietary class lookup remains a
separate, not-yet-filed PR.

## Notes for a future BACpypes3 PR

These changes are implemented in **this sample** so the scan graph is useful
end-to-end. They are also candidates to land upstream in
[JoelBender/BACpypes3](https://github.com/JoelBender/BACpypes3) so every RDF
consumer gets them without a post-pass. Do not treat this section as a filed
PR — open one on bacpypes3 separately if you want the library to emit them.

### 1. `rdf:type bacnet:Object` on every object (now in #193)

Done upstream in #193 (see above), with the full class chain. The table
below is kept for builds without it.

| | |
|---|---|
| **Where** | `bacpypes3/rdf/core.py` → `DeviceGraph.create_object` |
| **Today** | `create_device` already adds `(device_iri, RDF.type, BACNET.Device)`. `create_object` writes `bacnet:object-type` and `bacnet:object-identifier` and `bacnet:contains`, but **no** `rdf:type`. |
| **Should emit** | `(object_iri, RDF.type, BACNET.Object)` (the `BACNET.Object` term already resolves). Optionally also a more specific class if/when the RDF data model defines per-type classes. |
| **Why** | Downstream SPARQL / SHACL expect `?obj a bacnet:Object`. Without the type triple, `sh:targetClass bacnet:Object` and simple `a bacnet:Object` queries miss every object even though `object-type` is present. |
| **Sample workaround** | `type_as_object()` in `bacnet_site_scan.py` adds the triple after every `create_object` call when the library did not. |

### 2. Richer network / topology modeling in the library graph

| | |
|---|---|
| **Where** | `bacpypes3/rdf/core.py` (`BACnetGraph.create_device` address blank node) and/or a small topology helper next to the RDF apps |
| **Today** | Device nodes get `bacnet:device-address` with `network-number` + `mac-address` + `rdfs:label`. There is no first-class Network or Router node, no link-layer tag, and no reachability / last-seen from a scan. |
| **Should emit (proposal)** | Optional, clearly-named predicates (library namespace or bacnet:) for: the network a device is on; the router that reaches it; link layer (`bacnet-ip` vs `bacnet-mstp`); and scan-time reachability / error status when the graph is built from a live discovery. |
| **Why** | Root-cause analysis needs to tell **network reachability failures** apart from **controller failures** and **physical/point problems**. Address blank nodes alone are hard to query consistently across tools. |
| **Sample workaround** | `scan:Network`, `scan:Router`, `scan:onNetwork`, `scan:reachedVia`, `scan:linkLayer`, `scan:reachable`, `scan:discoveryStatus`, `scan:propertyNotRead`, `scan:readAt` in this script's own `urn:bacnet-site-scan:` namespace. |

Open library work for this is [BACpypes3 #194](https://github.com/JoelBender/BACpypes3/pull/194).

### 3. Out of scope for bacpypes3 (stay in this sample)

- CSV output, PriorityArray P1-P16 columns, and the Command note
- Completeness report, shapes files, SPARQL demos, and optional SHACL
- Provenance (`prov:Activity`) and scan tool string
- Scan-side speed controls (concurrency, timeouts, RPM chunk size)
- Any site- or vendor-specific heuristics beyond address-form link-layer inference
