# SHACL walkthrough for BACnet site-scan graphs

This note is a beginner-friendly tour of SHACL as used in this sample. The BACnet
RDF data model itself is csml2rdf's `bacnet.ttl` ([JoelBender/csml2rdf](https://github.com/JoelBender/csml2rdf));
here we focus on **your** completeness rules for names, descriptions, and units
on top of a saved scan.

## Two graphs

SHACL validation always compares two RDF graphs:

| Graph | Role in this sample |
|---|---|
| **Data graph** | A saved scan such as `site_scan.ttl` (devices, objects, properties) |
| **Shapes graph** | Rules in `object_basics.ttl` or `object_basics_strict.ttl` |

A SHACL engine walks the data graph, finds nodes that match each shape's
**target**, and checks **constraints**. It returns a **validation report**: does
the data conform, and which nodes broke which rules.

You do not need SHACL to use the sample. `completeness_report.py` runs the same
logical checks with rdflib and SPARQL by default. Add `--shacl` when you want a
standard SHACL report or to reuse tooling that expects one.

## Node shapes and property shapes

A **node shape** (`sh:NodeShape`) describes requirements for whole RDF nodes
(for example, each BACnet object IRI).

A **property shape** is usually written inline inside the node shape as
`sh:property [ ... ]`. It constrains one predicate (`sh:path`) on those nodes:
how many values are allowed, their datatype, string patterns, and so on.

From `object_basics.ttl`:

```turtle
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

- `bacnet:ObjectShape` is the node shape.
- The bracketed block is a property shape on `bacnet:object-name`.
- `sh:minCount 1` means at least one value must exist.
- `sh:pattern "\\S"` means the value must contain a non-whitespace character
  (so an empty string `""` fails).

## Targets: which nodes get checked

SHACL only runs constraints on nodes that match a shape's **target**:

| Target | Meaning in this sample |
|---|---|
| `sh:targetClass bacnet:Object` | Every node with `rdf:type` including `bacnet:Object` |
| `sh:targetObjectsOf bacnet:contains` | Every object linked from a device with `bacnet:contains` |

The sample uses both. `bacnet:TypeContainedObjects` applies a SHACL-AF
`sh:TripleRule` so anything a device contains is typed `bacnet:Object` before
other checks run. That helps older scans that have properties but no explicit
`rdf:type` triple.

## Constraints used here

| Constraint | What it checks | Example failure |
|---|---|---|
| `sh:minCount` | At least N values along `sh:path` | No `bacnet:description` triple at all |
| `sh:pattern` | String matches a regular expression | `bacnet:description ""` (blank) |
| `sh:minLength` | String length (in `object_basics_strict.ttl`) | Name shorter than 12 characters |
| `sh:sparql` | Custom SPARQL `SELECT` over the data graph (this sample's units rule) | Analog object with no `bacnet:units` |

Analog units use a **SPARQL constraint** because units apply only to
`analog-input`, `analog-output`, and `analog-value` objects, not to every
`bacnet:Object`. The property shape on `bacnet:units` in the same node shape
carries metadata for the fast rdflib report path only; the SPARQL constraint
is what a SHACL engine enforces.

## Missing versus blank (different defects)

These show up in both the completeness CSV and SHACL reports, but the words
mean different things:

| Situation | In the graph | Completeness status | Typical SHACL result |
|---|---|---|---|
| **Missing** | No triple for that property | `missing` | `MinCountConstraintComponent` |
| **Blank** | Triple exists but value is empty or whitespace | `blank` | `PatternConstraintComponent` on `""` |

Fixing a **missing** description means getting the BACnet device (or its
configuration tool) to expose the property. Fixing a **blank** description
means replacing an empty string with meaningful text. The scanner only reads;
it does not write corrections back to controllers.

## Run validation

From `samples/bacnet-rdf` with the checked-in data (no live BACnet):

```bash
python completeness_report.py
python completeness_report.py --shacl
python sparql_demos.py --shacl
```

Optional engines (install one if you want `--shacl`):

```bash
pip install pyshacl
pip install pyshifty    # optional; often faster; wraps the Shifty engine
```

Windows (PowerShell), same commands after `env\Scripts\activate`.

Use `--shapes object_basics_strict.ttl` to swap rule files without editing
Python. Use `--strict` with `--shacl` to exit non-zero when the graph does not
conform (useful in CI). By default the report exits 0 even on a partial site,
because that is normal in the field.

Against the checked-in `site_scan.ttl`, `python completeness_report.py --shacl`
does **not** conform: 48 objects fail `bacnet:description` (2 missing, 46
blank). That is expected on real hardware.

## Read a validation report

Text reports from pyshacl or pyshifty share the same ideas. Each **result** is
one failed constraint on one **focus node** (the data node being checked):

| Field | What to do with it |
|---|---|
| **Focus Node** | The object IRI, e.g. `<bacnet://5007/analog-value,10007>`. Open it in the Turtle file or CSV. |
| **Result Path** | Which property failed, e.g. `bacnet:description`. |
| **Message** | Human text from `sh:message` in the shapes file. |
| **Value Node** | The offending literal when present (often `""` for blank strings). |
| **Source Shape** | The shape that produced the result, usually the property shape (for example the blank node holding `sh:path bacnet:description`). |

The completeness CSV maps the same objects to columns `NameStatus`,
`DescriptionStatus`, `UnitsStatus`, and `Failed` (`property:status` pairs). Use
the CSV for spreadsheets and ticketing; use SHACL when you need a standard report
for another tool.

## Correcting data (expectations vs devices)

1. **Tighten or relax rules** — Edit `object_basics.ttl`, copy it to a site-specific
   file, or start from `object_basics_strict.ttl` as an example with minimum
   string lengths.
2. **Fix BACnet metadata** — Use the vendor tool or programming station to set
   object names, descriptions, and engineering units, then re-run
   `bacnet_site_scan.py` on a test network (read-only).
3. **Do not patch Turtle alone for operations** — Editing `site_scan.ttl` by hand
   can make validation pass while the live site is still incomplete. Treat Turtle
   as a scan artifact.

## Validate against the full csml2rdf data model (optional)

Download `bacnet.ttl` from csml2rdf and run:

```bash
python sparql_demos.py --csml path/to/bacnet.ttl
```

That checks the scan against the published BACnet RDF data model shapes. A full
site scan will report many `MinCount` results for properties the scanner does not
read (for example `property-list`). See `NOTES.md` for what to expect. That
is separate from the **completeness** shapes in `object_basics.ttl`, which only
cover naming hygiene.

## Optional tools (not required for this sample)

| Tool | Why we mention it | Used here? |
|---|---|---|
| [pyshifty](https://pypi.org/project/pyshifty/) / [Shifty](https://shifty.gtf.fyi/) | Faster SHACL engine; same reports | Yes, optional via `--shacl` |
| [pySHACL](https://github.com/RDFLib/pySHACL) | Widely deployed SHACL validator | Yes, fallback for `--shacl` |
| [OntoEnv](https://github.com/gtfierro/OntoEnv) | Resolves `owl:imports` for large shape closures | No — our shapes are self-contained |
| Shifty SQLite projection | Query validation bindings in SQL | No — keeps dependencies light; SPARQL on rdflib is enough for tutorials |

## Further reading

- W3C SHACL: https://www.w3.org/TR/shacl/
- SHACL Advanced Features (SHACL-AF rules, used by `bacnet:TypeContainedObjects`): https://www.w3.org/TR/shacl-af/
- This sample's default shapes: `object_basics.ttl`
- Stricter example shapes: `object_basics_strict.ttl`
