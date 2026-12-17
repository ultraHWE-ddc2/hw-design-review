# Hand review checklist

Checks the tool does not make. A reviewer does them by reading the netlist and
the manufacturers' documents. Each is a kind of defect that hand review has
caught; each names what it needs and what to report.

## How to do a hand check

1. **Hand findings are not tool results.** Report them in their own section,
   as "found by hand review", after the tool's report. They never change a
   rule outcome or a label, and a hand check that found nothing is not a pass.
2. **Trace the whole net.** Where a check says *needs the netlist*, list every
   pin on the net from the design file before concluding anything. Follow each
   series resistor, ferrite, fuse, link and bus switch to the net on its far
   side and list that net too. Do not stop at the first resistor.
3. **Primary sources only.** A number comes from the manufacturer's datasheet,
   product specification or controlled drawing, or from the standard itself.
   Cite document number, revision or date, and page. A product web page, a
   distributor attribute table, a library parameter or a BOM description is
   not a source; neither is memory of an earlier review.
4. **If the source cannot be read, the check is not done.** Say which document
   is missing. Do not fill the gap with an assumed value.
5. **Show the reasoning.** State the datasheet number, the circuit value, the
   calculation and the comparison, so the engineer can repeat it.
6. **Grade each finding** Major (will not work, or can be damaged), Minor
   (works, with a risk or a margin problem) or Cosmetic (documentation only).

The examples below use parts chosen to show the pattern; they are not taken
from a reviewed design. Each was confirmed against the cited document on
2026-12-16. They are not facts about the design under review: read the current
revision of the document for the part in front of you.

## 1. Multi-winding parts

*Needs the netlist and the manufacturer's circuit diagram.*

For every common-mode choke, transformer and coupled inductor, take the winding
pairs (which terminals are the two ends of each winding) from the
manufacturer's circuit diagram and compare them with the pins on each net. Do
not take them from the schematic symbol. Flag a symbol drawn transformer-style
whose through path is not left to right: it invites wiring a line across one
winding instead of through it.

Report: the winding pairs with the document reference, the net on each
terminal, and whether each line enters and leaves through one winding.

Example: Pulse Electronics data sheet P688 (09/19), "SMT Common Mode Chokes,
1.0A to 20.0A". The four-terminal packages are drawn with one winding between
terminals 1 and 2 and the other between terminals 3 and 4 (schematics, pp. 4
to 7). The eight-pin PA2741NL and PA2742NL are different: a note on p. 4 says
pins (1,2) and (4,3) are to be connected together on the board to form one
winding, and pins (8,7) and (5,6) to form the other, and that the ratings hold
for that configuration. The pairing is therefore not the same across one data
sheet, and pin numbers alone do not give it. A line wired in on a terminal of
one winding and out on a terminal of the other is carried through neither;
each terminal is joined, through the winding's DC resistance (table, p. 1), to
whatever is on the other end of its own winding.

## 2. Internal pull-ups and pull-downs

*Needs the netlist and the datasheet.*

For every reset, enable, strap and interrupt pin, read the pin description and
the electrical table for an internal resistor and its range. With every
external resistor on the net, compute the voltage of the undriven node at the
minimum, typical and maximum internal value, and compare it with VIL and VIH.

Report: the internal resistor range, the external parts on the net, the three
node voltages and the thresholds.

Example: KSZ8081RNA/RND, Microchip datasheet DS00002199F (2021). RST# (pin 24)
is an input with an internal pull-up (Table 2-1 and Note 2-1, p. 8). Table
6-1, p. 35, at 25 °C and VDDIO = 3.3 V: internal pull-up resistance 30 kΩ
minimum, 45 kΩ typical, 73 kΩ maximum; VIH 2.0 V minimum, VIL 0.8 V maximum.
An external 10 kΩ pull-down therefore holds the undriven pin at 0.83 V, 0.60 V
or 0.40 V (computed as 3.3 V × 10 / (10 + R)): above the VIL maximum at the
low end of the pull-up range, so a low is not guaranteed. With 4.7 kΩ the
worst case is 0.45 V.

## 3. Datasheet limits on supporting passives

*Needs the BOM, the IC datasheet and the passive's datasheet.*

For every regulator, boost converter, charge pump, supervisor and transceiver,
extract each numeric limit the datasheet places on an external part:
inductance range, DCR maximum, saturation current minimum, ESR range,
capacitor minimum and maximum, timing-capacitor equations. Check the BOM
part's own datasheet against each limit, at the worst-case end of its
tolerance.

Report: one row per limit, with the IC's requirement, the BOM part's value and
both document references.

Example: LM1117, TI datasheet SNOS412Q (February 2000, revised January 2023),
section 9.2.2.1.3 "Output Capacitor", p. 15: the minimum output capacitance is
10 µF if a tantalum capacitor is used, and the ESR of the output capacitor
should range between 0.3 Ω and 22 Ω. The limit has two ends: a BOM capacitor
whose own datasheet puts its ESR below 0.3 Ω is outside the range just as one
above 22 Ω is. The datasheet does not mention ceramic capacitors at all, so it
gives no ground for assuming one is acceptable.

## 4. Datasheet rules that depend on context

*Needs the datasheet and the circuit values.*

When a datasheet gives a ratio or a rule of thumb, state what case the rule
assumes and whether the circuit is that case, before flagging a defect. Report
the reasoning, not only the rule.

Example: TPS22965, TI datasheet SLVSBJ0F (August 2012, revised August 2016),
section 10.1.3, p. 18: a CIN to CL ratio of 10 to 1 is recommended, to
minimise the dip on VIN from inrush at start-up. The same paragraph says the
ratio is not required for the device to work, and that a smaller ratio can be
offset by more capacitance on the CT pin for a longer rise time. The CT pin
sets the slew rate (section 9.3.1, p. 17), and the inrush equation is in
section 10.2.2.1, p. 20. A ratio below 10 to 1 is a finding only if the inrush
computed from the configured rise time and CL is more than the supply can
deliver without the dip.

## 5. Reset and watchdog paths against programming and debug

*Needs the netlist and the datasheet.*

For every hardware watchdog, supervisor and power-cycle path, work out what
happens when the MCU is halted by a debugger, or is being programmed, for
longer than the timeout. Require a documented way to disable it (a jumper, the
part's own disable pins, a capacitor-pin strap) and a firmware note on
servicing the watchdog during long flash operations.

Report: the timeout, what the watchdog output drives, every disable route the
part offers, and which of them the board makes reachable.

Example: MAX6369 to MAX6374, datasheet 19-1676 (Rev 9, 3/19). Setting
SET2, SET1, SET0 = 0, 1, 1 disables the watchdog on every part in the family
(Table 1, p. 7, and p. 9); WDO is high while it is disabled, and the set
inputs may be hard wired or driven by logic and changed during operation
(p. 9). On a timeout WDO pulses low; it is open-drain on the MAX6369, MAX6371
and MAX6373 and push-pull on the others (p. 6). The datasheet offers no other
disable route and gives no reason for using this one, so the debug and
programming case is the reviewer's to raise. A board that hard-wires the set
inputs to a timeout, with no fitted way to select 0, 1, 1, leaves the watchdog
running while the MCU is halted; trace what WDO drives to see the result.

## 6. USB ports

*Needs the netlist, the power switch datasheet and the USB specifications.*

For host and downstream-facing ports, check the VBUS bulk capacitance against
USB 2.0 section 7.2.4.1 (120 µF, counted per hub, not per port), and the power
switch's behaviour when VBUS is driven from outside (reverse current). For a USB
Type-C downstream-facing port, check that VBUS is enabled only after a sink is
detected on CC; if it is not, record the non-compliance and the mitigation.

Report: the capacitance on each VBUS net, the clause it is compared with, the
switch's reverse-current behaviour with its datasheet reference, and how VBUS
is gated.

Example: Universal Serial Bus Specification Revision 2.0 (27 April 2000),
section 7.2.4.1 "Inrush Current Limiting", p. 177, and Table 7-7, p. 178: the
VBUS lines of a hub's downstream-facing ports are bypassed with no less than
120 µF of low-ESR capacitance per hub. The section speaks of hubs; a host is
covered through its root hub. USB Type-C Cable and Connector Specification
Release 2.0 (August 2019), section 4.4.2, p. 141: a source's VBUS pin stays
unpowered until a sink is attached and returns to unpowered on detach;
section 4.5.2.2.8.2, p. 176: attachment is Rd seen on one CC pin for the
debounce time, with VBUS at vSafe0V. Later Type-C releases were not read.

## 7. ESD and TVS parts

*Needs the netlist and the protection part's datasheet.*

Match the diode class to the line. Low-capacitance parts in 0201 belong on
high-speed data lines; on resets, enables and slow I/O prefer a package that
can be reworked by hand. Check the stand-off voltage against the highest
legitimate signal level on the pin, including every protocol a shared
multiprotocol pin can carry. Note inconsistent designator classes for
protection parts (D against U) as Cosmetic.

Report: line, part, capacitance, stand-off voltage, and the highest legitimate
level with its source.

Example: MAX3160E/MAX3161E/MAX3162E, datasheet 19-3580 (Rev 1, 5/15). The
MAX3160E has common transmitter outputs and receiver inputs for its RS-232
and RS-485/RS-422 transceivers (p. 15), selected by one mode pin (pin
description, p. 9). The RS-232 output voltage swing is ±5 V minimum and
±5.4 V typical with both outputs loaded with 3 kΩ (p. 3). A protection part on
a pin that can carry either protocol needs a stand-off above the RS-232 level,
in both polarities, not only above the RS-485 level.

## 8. Connectors as a mated pair

*Needs the BOM and the controlled specification or drawing of every piece.*

For each connector record the board part, the mating housing or plug, the
contacts and the cable. Check:

- **Retention type** of the board part against its mate (latch against
  screw-lock, friction lock against none).
- **Operating temperature** of every piece and of the mated set, from the
  controlled product specification or drawing, quoted with document number
  and date. A product page or distributor attribute does not count.

Report: one row per piece with part number, retention type, temperature range
and document reference; then the weakest piece.

Example, mating variant: Lumberg data sheet "2,5 MSFQ" (06/2024), a Minimodul
pin header with locking latch. A drawing note on p. 2 says a two-pole
connection with crimp connector 3114/3111 is possible only with the special
version 2,5 MSFQ 02 (3114). A BOM that lists the standard two-pole header with
a 3114 housing is a finding, although both parts are in the same family and
each sheet names the other as a counterpart.

Example, temperature: the same mated set. The header's data sheet gives
-40 °C/+120 °C (06/2024, p. 2); the 3114 crimp housing gives -25 °C/+100 °C
(data sheet "3114", 10/2025, p. 2), and so does the 3111 01 L crimp contact
(02/2024, p. 2). Neither sheet states a rating for the mated set, so it is no
better than the weakest piece: -25 °C to +100 °C. Reading only the header's
sheet would overstate it at both ends. These sheets carry a date and no
revision letter; quote the date.

No retention example: no controlled document was found that states two locking
styles do not mate.

## 9. Footprints of managed components

*Needs the PCB library or a pad report; the netlist alone is not enough.*

After any part substitution, confirm the footprint still belongs to the new
part: same package, pin count, body and lead style. Run a pad check for
unnamed and duplicate pad designators, including mechanical pads such as
locating pegs. Compare hole-to-lead clearance with the project rule, and treat
a manufacturer's recommended pattern for a connector as a separate class to be
accepted by the engineer, not as a violation.

Report: part, footprint name, what was compared, and each unnamed or duplicate
pad.

No example: no footprint data was available to confirm one.

## 10. Net direction and navigation

*Needs the schematic or its port and pin lists; the Protel netlist carries no
ports.*

Nets that cross sheets should have ports with their I/O type set, and symbol
pins should carry an electrical type, so that ERC can check direction. Report
missing ones as a documentation finding, with a count per sheet. Pins typed
passive on an IC are the usual cause of rule R-CONN-002 being unable to judge
a net.

## 11. Enable and write-protect pins

*Needs the netlist.*

Before reporting a pin as permanently tied, list every pin on its net. A
pull-up or pull-down together with a controller GPIO is the correct
default-safe arrangement, not a defect.

Report: every pin on the net, and the state with the GPIO undriven.

Example: 24AA64/24LC64/24FC64, Microchip datasheet DS20001189V (01/2025),
section 2.4, p. 6: the WP pin must be connected to either VSS or VCC; tied to
VSS, writes are enabled, and tied to VCC, writes are inhibited while reads are
not affected. The datasheet defines no behaviour for a floating WP. A pull-up
on WP together with an MCU GPIO therefore protects the memory by default,
keeps the pin defined while the GPIO is not driving, and lets firmware enable
a write. That is correct, and is not "WP tied high".

## 12. A human reviewer's comments

*Needs the netlist.*

When given a reviewer's comments, verify each one in both directions: it may
be right, and it may be wrong. Record the wrong ones with the evidence in the
same table as the confirmed ones, each with severity Major, Minor or Cosmetic.
Typical wrong comments: two resistors read as a divider when they are on
different nets, and a pin read as tied to a rail when a GPIO is also on the
net.

Report: one table with comment, verdict, evidence (the pins on the net) and
severity.
