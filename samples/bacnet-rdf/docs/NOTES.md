# Notes for the BACnet-to-RDF sample

Day-to-day orientation is in `README.md`. SHACL concepts and validation reports
are in `shacl-walkthrough.md`. Agent-oriented query notes are `priority-array.md`
and `text-to-sparql.md`.

## Install

bacpypes3 **0.1.0 or later** is required (earlier PyPI releases lack the RDF
encoding used here). The RDF work landed in
[#181](https://github.com/JoelBender/BACpypes3/pull/181),
[#183](https://github.com/JoelBender/BACpypes3/pull/183), and
[#193](https://github.com/JoelBender/BACpypes3/pull/193) and ships in 0.1.0+
with Protocol Revision 31.

```bash
pip install "bacpypes3>=0.1.0" ifaddr rdflib
```

Linux / macOS from a fresh virtual environment:

```bash
python3 -m venv env
source env/bin/activate   # Windows: env\Scripts\activate
pip install "bacpypes3>=0.1.0" ifaddr rdflib
python bacnet_site_scan.py --check-fix
```

Windows (PowerShell):

```powershell
py -3 -m venv env
env\Scripts\pip install "bacpypes3>=0.1.0" ifaddr rdflib
env\Scripts\python bacnet_site_scan.py --check-fix
```

`--check-fix` prints whether the #181 / #183 RDF fixes are present and exits 0
only if they are. Each scan also prints whether the #193 class chain is present.
PyPI 0.0.110 and earlier predate these fixes; do not use them for this sample.
Optional: `pip install pyshacl` or `pip install pyshifty` for `--shacl`.

You do not need to clone BACpypes3 just to install the library.

## Related samples

Smaller RDF examples in the repo:

- `samples/discover-devices-rdf.py` — Who-Is to Device nodes in Turtle
- `samples/discover-objects-rdf.py` — per-device object discovery to Turtle

This directory adds CSV exports, topology, completeness reporting, SPARQL demos,
and optional SHACL.

## Running scripts

Run from `samples/bacnet-rdf`. Default paths such as `site_scan.ttl` resolve
relative to each script file, so commands work from the repo root too.

UDP port **47808** must be free on the scanning machine (close YABE, Workbench,
Niagara, and similar tools). `--address` is the local NIC in `ip/prefix` form.

```bash
cd samples/bacnet-rdf
python bacnet_site_scan.py --check-fix
python bacnet_site_scan.py --address <ip/prefix> --discover-only
python bacnet_site_scan.py --address <ip/prefix>
python completeness_report.py
python sparql_demos.py
python sparql_demos.py --shacl
python sparql_demos.py --csml bacnet.ttl   # download bacnet.ttl from csml2rdf first
python upgrade_ttl_2024.py --ttl old.ttl --out old_2024.ttl
python test_completeness_report.py
```

`--discover-only` lists devices and routers without writing files. Each full scan
overwrites prior outputs unless you pass `--stamp` or `--out-dir`. After writing,
the scanner re-reads its outputs and exits 0 on PASS or 2 on FAIL (`--no-validate`
skips validation).

The Command column in the object CSV summarizes the priority array (`P8
manual-operator`, `relinquished`, and similar). That is not writer identity;
writer identity needs `value-source` (protocol revision 21+). See
`priority-array.md`.

## Files and outputs

| File | Role |
|---|---|
| `bacnet_site_scan.py` | Read-only BACnet/IP scanner |
| `completeness_report.py` | Offline completeness CSV from Turtle |
| `sparql_demos.py` | Seven read-only SPARQL demos |
| `upgrade_ttl_2024.py` | Rewrite pre-2024# Turtle to the current namespace |
| `test_completeness_report.py` | Fixture tests |
| `object_basics.ttl` | Default completeness shapes |
| `object_basics_strict.ttl` | Example stricter name/description lengths |
| `site_scan.*` | Checked-in sample bench scan (use without live BACnet) |

| Output | Contents |
|---|---|
| `site_scan.csv` | One row per object (values, priority array, command note) |
| `site_scan_devices.csv` | One row per device (vendor, model, services, gaps) |
| `site_scan.ttl` | RDF Turtle in `http://data.ashrae.org/bacnet/2024#` |
| `site_scan_topology.csv` | Routers, networks, device placement |
| `site_scan_completeness.csv` | Completeness report for the sample Turtle |

## Completeness report

`completeness_report.py` reads a saved Turtle file (no BACnet traffic) and
writes one CSV row per object. Default checks match `object_basics.ttl`:
non-blank `object-name` and `description` on every object, and `units` on analog
objects.

| Column | Meaning |
|---|---|
| DeviceID, ObjType, ObjInst, ObjectIdentifier | Which object |
| Name, Description, Units | Value as scanned (Units is empty when the check does not apply) |
| NameStatus, DescriptionStatus, UnitsStatus | `pass`, `blank`, `missing`, `too-short`, `no-match`, or `n/a` |
| Failed | Semicolon-separated `property:status` values that did not pass; empty if complete |
| RowStatus | `complete` or `partial` |

`blank` means the property is present but empty or whitespace. `missing` means
the triple is not in the graph (the device did not return it). `too-short` and
`no-match` apply only when the shapes file sets `sh:minLength` or a stricter
`sh:pattern`.

Flags:

```bash
python completeness_report.py --partial-only
python completeness_report.py --complete-only
python completeness_report.py --search Priority
python completeness_report.py --shapes object_basics_strict.ttl
python completeness_report.py --shacl
python completeness_report.py --shacl --strict
```

Pass `--shapes` to use another Turtle file without editing code.
`object_basics_strict.ttl` is an example that also requires names of at least 12
characters and descriptions of at least 24.

The default report uses rdflib and SPARQL and needs no SHACL library. `--shacl`
uses pyshifty when it is installed, otherwise pyshacl. The report exits 0 even
when the graph does not conform, because that is normal on a real site; add
`--strict` with `--shacl` to exit 1 instead (for CI). Older scans that lack
`rdf:type bacnet:Object` still validate: the report types anything a device
`bacnet:contains` before checking, and the shapes file has a SHACL-AF rule for
engines that support it.

`python test_completeness_report.py` runs the fixture tests, including a
synthetic blank description. Nothing is written to a live device.

See `shacl-walkthrough.md` for SHACL report fields and missing versus blank.

## Large sites

Stay polite on real networks, especially MS/TP:

| Option | Default | Notes |
|---|---|---|
| `--device-concurrency` | 1 | Raise only on BACnet/IP not sharing an MS/TP trunk |
| `--object-concurrency` | 1 | Parallel reads per device |
| `--timeout` | 10 | Seconds per property read |
| `--rpm-chunk` | auto | 16 on IP, 8 on MS/TP |
| `--pace` | 0 | Optional delay after each read |
| `--probe-unknown-priority-array` | off | Extra reads for proprietary types |

Start with `--discover-only`, then scan at defaults before raising concurrency.

## SPARQL demos

`sparql_demos.py` runs seven inventory and diagnostics queries against saved
Turtle. Comments in the file document example row counts for `site_scan.ttl`.
Older scans in `http://data.ashrae.org/bacnet/` are upgraded to `2024#` in memory
on load.

## RDF encoding (bacpypes3 0.1.0+)

Namespace: `http://data.ashrae.org/bacnet/2024#` (csml2rdf alignment via #193).

| Topic | Before 0.1.0 | 0.1.0+ |
|---|---|---|
| Namespace | `.../bacnet/` | `.../bacnet/2024#` |
| Object typing | often absent | full `rdf:type` class chain per object |
| `object-identifier` | typed literal | plain string `type,instance` |
| `priority-array`, lists | Python `repr` strings | RDF lists / null slots |
| `status-flags` | could error on write | BAC enumeration terms |
| Dates/times | XSD types | csml2rdf string patterns |

Details of the 0.1.0 encoding:

- **Lists and arrays (#181).** `priority-array`, `state-text`, and other
  ArrayOf/ListOf properties are RDF lists instead of Python text. A priority
  array has 16 slots, for example `[ bacnet:real "12.0"^^xsd:float ]`, and an
  empty slot is `[ bacnet:null bacnet:Null ]`.
- **Status flags (#181).** `status-flags` with any bit set is a list of
  enumeration terms, for example
  `( bacnet:StatusFlags.fault bacnet:StatusFlags.overridden )`.
- **Any values (#183).** `schedule-default` and `relinquish-default` (when read
  as AnyAtomic), trend-log `any-value` records, and `PropertyValue` values are
  real RDF instead of Python text.
- **Class chain (#193).** Every object carries each class in its chain, for
  example `bacnet:AnalogInputObject` and `bacnet:Object`. Object types with no
  standard class use `bacnet:ProprietaryObject` and `bacnet:Object`. Queries
  need no RDFS reasoner: `?o a bacnet:Object` matches directly.
- **Object identifiers (#193).** `object-identifier` is a plain string in
  `type,instance` form, such as `"analog-input,1"`.
- **Dates and times (#193).** `local-date` is `"YYYY-MM-DD D"`, where D is the
  day of week (1 = Monday), for example `"1970-02-23 1"`. `local-time` is
  `"HH:MM:SS.hh"`, for example `"18:37:29.85"`. `DateTime` stays `xsd:dateTime`.
  Later builds follow Addendum 135-2024ct (YY.1.11 - YY.1.14) instead: a
  complete Date is `"1970-02-23"^^xsd:date`, a Time without hundredths is
  `"18:37:29"^^xsd:time`, and a value with unspecified fields or hundredths
  is a typed pattern string, `"*-12-25 *"^^bacnet:datePattern` or
  `"18:37:29.85"^^bacnet:timePattern`. The untyped strings still decode.
- **Device instance.** `device-instance` is typed `xsd:nonNegativeInteger`.

The scripts still work with older builds. `bacnet_site_scan.py` takes the
namespace from the installed bacpypes3 and adds `bacnet:Object` when the library
did not. `sparql_demos.py` and `completeness_report.py` move an older scan's
terms to `2024#` in memory when they load it.

`upgrade_ttl_2024.py` rewrites older Turtle files offline. The checked-in
`site_scan.ttl` is a small public test-bench graph in the current encoding; CSV
rows match that snapshot (no new live traffic required for tutorial commands).

### csml2rdf `--csml` validation

With `bacnet.ttl` from [csml2rdf](https://github.com/JoelBender/csml2rdf),
`python sparql_demos.py --csml bacnet.ttl` validates against the full BACnet RDF
data model. Expect many `MinCount` findings for properties this scanner does not
read (`property-list`, detailed file-object fields, and similar). Against the
checked-in `site_scan.ttl` and the `bacnet.ttl` published on csml2rdf `main`
(pyshacl 0.40.2), the run reports 145 results on scan nodes:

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
| 2 | Class | `reliability` | a proprietary reliability value is not in `bacnet.ttl` |
| 1 | Node | `time-of-device-restart` | the TimeStamp blank node has no `rdf:type` |

None of these results is a datatype or pattern failure. All object identifiers
and the local-date and local-time strings pass, including `device,0`: the
published `bacnet.ttl` accepts instance 0, which BACnet allows (routers often
use device 0).

### Sample scan provenance namespace

The scanner adds `scan:` terms (`urn:bacnet-site-scan:`) for topology,
reachability, read timestamps, and properties that could not be read. Upstream
topology in the core library is discussed in
[BACpypes3 #194](https://github.com/JoelBender/BACpypes3/pull/194).