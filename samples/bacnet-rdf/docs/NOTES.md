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

`completeness_report.py` writes one CSV row per object with pass/blank/missing
status per property. Default checks match `object_basics.ttl`. Flags:

```bash
python completeness_report.py --partial-only
python completeness_report.py --complete-only
python completeness_report.py --search Priority
python completeness_report.py --shapes object_basics_strict.ttl
python completeness_report.py --shacl
python completeness_report.py --shacl --strict
```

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

`upgrade_ttl_2024.py` rewrites older Turtle files offline. The checked-in
`site_scan.ttl` is a small public test-bench graph in the current encoding; CSV
rows match that snapshot (no new live traffic required for tutorial commands).

### csml2rdf `--csml` validation

With `bacnet.ttl` from [csml2rdf](https://github.com/JoelBender/csml2rdf),
`python sparql_demos.py --csml bacnet.ttl` validates against the full BACnet RDF
data model. Expect many `MinCount` findings for properties this scanner does not
read (`property-list`, detailed file-object fields, and similar). One common
pattern finding is `device,0` when the published `bacnet.ttl` still uses an
instance pattern that excludes zero; BACnet allows device instance 0 (routers).
The encoder writes legal identifiers; updating the data model shape file is a
csml2rdf concern.

### Sample scan provenance namespace

The scanner adds `scan:` terms (`urn:bacnet-site-scan:`) for topology,
reachability, read timestamps, and properties that could not be read. Upstream
topology in the core library is discussed in
[BACpypes3 #194](https://github.com/JoelBender/BACpypes3/pull/194).