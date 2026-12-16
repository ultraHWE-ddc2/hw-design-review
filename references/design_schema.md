# Typed design file: `hwreview.design/1`

The ECAD parser writes this JSON file; every 1A rule reads it. Loading
validates the whole file and lists every problem at once
(`python -I scripts/hwreview_cli.py validate-design design.json`). The loader
in `scripts/hwreview/design.py` is the source of truth for this document.

Reference designators are canonicalised to upper case. Pin numbers are
strings (numbers are accepted and converted).

## Top level

| Key | Required | Meaning |
| --- | --- | --- |
| `schema` | yes | Must be `"hwreview.design/1"`. |
| `design` | yes | `name`, `revision` (required); `source_tool`, `source_format`, `source_netlist_sha256` (optional). `source_netlist_sha256` is the SHA-256 of the raw netlist the file was parsed from; the baseline check needs it. |
| `capabilities` | yes | What the export carried. One entry per capability: `{"present": true/false, "note": "how established or why absent"}`. Capabilities not listed count as absent. |
| `components` | yes | List of components (below). |
| `nets` | yes | List of nets (below). |
| `ports` | no | Hierarchical ports, off-sheet connectors and global labels (below). |
| `net_ties` | no | `{"refdes": "NT1", "nets": ["AGND", "GND"]}` per net-tie part. |
| `derivation` | no (yes for traced runs) | Written by the parser: `parser`, `parser_version`, `inputs` (SHA-256 of the netlist, the pin-attribute file and the EDIF export the part parameters came from) and `options` (name, revision, completeness assertion, No ERC and No BOM conventions). `hwreview run` re-derives the file from the supplied exports and refuses it if anything differs. |

## Capabilities

| Capability | Meaning | Rules that need it |
| --- | --- | --- |
| `pin_electrical_types` | every pin has an electrical type | R-CONN-002, R-VAR-002 |
| `no_connect_markers` | intentional no-connects are marked on pins | R-CONN-003 |
| `complete_pin_lists` | every package pin is listed, hidden power pins too | R-CONN-003 |
| `hierarchy` | sheet paths for parts and nets, and ports | R-PORT-001; scope in R-NAME-001 |
| `net_ties` | net-tie parts are identified | (reserved) |
| `component_values` | the schematic value attribute is exported | R-BOM-003 |
| `component_footprints` | the footprint attribute is exported | R-BOM-004 |
| `schematic_dnp` | the schematic DNP attribute is exported | R-BOM-005 |
| `component_parameters` | each part's library parameters are exported in full | R-DER-001, R-I2C-001 |

A declared `pin_electrical_types` capability must be borne out by the data,
or loading fails (Astra A-28): every pin needs a type. The part-level
capabilities (`component_footprints`, `hierarchy`, `schematic_dnp`) say the
export carries the field; a single part without a value does not stop the
load, and the rule that uses the field reports that part as indeterminate.

## Component

| Key | Required | Meaning |
| --- | --- | --- |
| `refdes` | yes | Unique reference designator. |
| `pins` | yes | List (empty for parts without pins, such as fiducials). |
| `value`, `footprint`, `mpn`, `manufacturer` | no | Schematic attributes. |
| `sheet` | no | Sheet path, for example `/power/`. |
| `parameters` | no | Library parameters of the part, as text: `{"Voltage Rating": "50V", "Capacitance": "10uF"}`. What the library says, not what the datasheet says. |
| `dnp` | no | Schematic DNP attribute: `true`, `false`, or `null` when not exported. |

Pin: `number` (required, unique per component); `name`; `type`, one of
`input`, `output`, `bidirectional`, `tri_state`, `passive`, `power_in`,
`power_out`, `power` (a power pin of unknown direction), `open_collector`,
`open_emitter`, `no_connect`, `unspecified` or `null`; `hidden` (bool);
`no_connect` (bool: an intentional no-connect marker is on the pin).

## Net

| Key | Required | Meaning |
| --- | --- | --- |
| `name` | yes | Unique, hierarchy-qualified when local (for example `/power/EN`). |
| `nodes` | yes | `[{"refdes": "U1", "pin": "4"}, ...]`. Each must name a listed pin; a pin may be on one net only. |
| `sheet` | no | Set for nets local to one sheet; omit for global nets. |
| `kind` | no | `signal`, `power`, `ground`, or omitted when unknown. Power and ground nets count as sources for R-CONN-002, as do nets the configuration lists in `supply_nets`. |

Pins on no net are unconnected. Do not emit "unconnected-…" pseudo-nets.

## Port

`{"name": "EN", "sheet": "/power/", "net": "/power/EN", "kind": "hierarchical"}`.
`kind` is `hierarchical`, `off_sheet` or `global`.

## Altium: what `parse-altium` declares

| Capability | From the Protel netlist alone | With a pin-attribute CSV |
| --- | --- | --- |
| component_values | present (comment field) | present |
| component_footprints | present | present |
| pin_electrical_types | absent | present when every pin has a type |
| no_connect_markers | absent | present when the CSV has an intentional no-connect column, or a No ERC column with `--no-erc-means-nc` (applied to pins on no net only) |
| complete_pin_lists | absent | present with `--pins-complete-asserted-by NAME`: an assertion, checked against every netlist pin but not against an independent pin inventory |
| hierarchy | absent (no ports exported) | absent; part sheets are recorded |
| net_ties | absent | absent |
| schematic_dnp | absent (Altium keeps fitting in variants); present for a Protel 2.0 netlist parsed with `--no-bom-means-not-fitted`, which reads component kind "Standard (No BOM)" as not fitted | the same |
| component_parameters | absent: the netlist lists only some of each part's parameters | present with `--edif`: parameters from the EDIF export, cross-checked against the Protel 2.0 netlist |

### Pin-attribute CSV

One row per pin. Header names are matched case-insensitively:

| Field | Accepted headers |
| --- | --- |
| designator (required) | refdes, owner, component, component designator, part designator |
| pin (required) | pin, pin designator, pin number, designator |
| name | name, pin name, display name |
| electrical type | type, electrical type, electrical, pin type |
| hidden | hidden, hide, is hidden |
| intentional no-connect | no_connect, no connect, nc, intentional no-connect |
| No ERC directive | no erc, no_erc, noerc, no-erc |
| sheet | sheet, document, owner document, source document |

Rows shorter than the header are refused. Altium electrical types map as:
Input to input; I/O to bidirectional; Output to output; Open Collector to
open_collector; Open Emitter to open_emitter; Passive to passive; HiZ to
tri_state; Power to `power`, kept ambiguous because Altium does not separate
supply inputs from outputs, and never counted as a source. No ERC is kept
apart from intentional no-connect: Altium's No ERC suppresses ERC checks and
does not by itself mean a pin is meant to be unconnected. Booleans accept
true/false, yes/no, 1/0, x and empty (false).

## Minimal example

```json
{
  "schema": "hwreview.design/1",
  "design": {"name": "PCB1234", "revision": "B", "source_tool": "<ECAD>", "source_netlist_sha256": "<sha256>"},
  "capabilities": {
    "pin_electrical_types": {"present": true, "note": "from symbol pin types"},
    "no_connect_markers": {"present": true, "note": "NC flags exported"},
    "complete_pin_lists": {"present": false, "note": "hidden power pins not exported"}
  },
  "components": [
    {"refdes": "U1", "value": "LDO3V3", "footprint": "SOT-23-5", "sheet": "/power/", "dnp": false,
     "pins": [{"number": "1", "name": "VIN", "type": "power_in"}, {"number": "4", "name": "EN", "type": "input"}]},
    {"refdes": "R1", "value": "10k", "footprint": "R_0402", "sheet": "/power/", "dnp": false,
     "pins": [{"number": "1", "type": "passive"}, {"number": "2", "type": "passive"}]}
  ],
  "nets": [
    {"name": "VIN", "kind": "power", "nodes": [{"refdes": "U1", "pin": "1"}, {"refdes": "R1", "pin": "1"}]},
    {"name": "/power/EN", "sheet": "/power/", "nodes": [{"refdes": "U1", "pin": "4"}, {"refdes": "R1", "pin": "2"}]}
  ],
  "ports": [],
  "net_ties": []
}
```

The full pilot fixture in `scripts/tests/run_tests.py` (`pilot_design()`) is a
larger worked example.

## Layout directives in the exports

An ECAD tool can write layout directives on a net into both exports: a net
class and layout rules. `parse-altium` reads them where they appear in a known
shape and nowhere else:

- Protel netlist: after the last net, blocks of exactly four lines: `{`, a net
  name the file defines, one line holding a layout rule, `}`.
- EDIF: inside a `Net` block, after its `Joined` block, properties named
  `ClassName` (not empty) or `Rule` (a layout rule).

**A layout rule** is one line of this shape, established from real exports
and not from a format specification (`scripts/hwreview/layoutrules.py`):

    <rule name> [<setting> = <number><unit>  <setting> = <number><unit> ...]

for example `Length Constraint [Min Length = 0mm    Max Length = 50mm]`. The
rule name and the setting names are words of letters; each setting is a
number with an optional unit. A block whose text is anything else (node
references, free text, a rule with text after its bracket) is refused: it is
not read past because it sits where a directive would (round 14, A-94).

Three rule families have been seen in real exports: `Length Constraint`,
`Matched Net Lengths` and `Daisy Chain Stub Length`. A line of the same
shape under another name is read as opaque metadata and listed as
`unverified_families`. Its shape does not establish that it is a layout rule:
`Supply Voltage [Value = 12]` has the shape. The run says so prominently, and
an export that carries one is not accepted baseline evidence until someone
has established what the family means. Whether the exporter writes other
shapes is not established.

Anything else is refused, as before. The directives carry no connectivity and
are not evaluated by any rule. When an export carries any, the design file's
derivation block gains `layout_directives`: what each export stated, the nets
concerned, and `exports_agree`, false when the netlist and the EDIF do not
carry the same rules. A difference is a **baseline discrepancy**, to be
explained before the baseline is accepted. It is not a connectivity failure,
and it does not by itself show that the files come from different saved
states: the two exporters may write the same rules differently. A design file
made from exports with no directives has no such entry. A run lists the nets
in its notes, and says so when the exports differ.
