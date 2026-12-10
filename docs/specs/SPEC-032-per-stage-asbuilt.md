# SPEC-032 — Per-stage as-built documents

**Status:** accepted 2026-12-01 (owner's decision); built, pending live run ·
**Decision:** [ADR 0034](../adr/0034-asbuilt-chapters-snapshot-and-documents.md) · **Tracker:** BL-67 ·
**Amends:** SPEC-002 (array and run sections), SPEC-018 (replication as-built), SPEC-026 (handover
status) · **Source:** the 2026-12-01 review of the as-built with the storage practice lead, and the
layout of the practice's reference SAN and storage as-built (kept outside git: it holds customer data)

## 1. Problem

The tool writes one as-built document for the whole run. The practice hands a customer one document
per stage of the engagement: initialisation; discovery and SAN zoning; storage provisioning; later
replication. Its reference as-built also carries three things ours lacks: a port map per SAN switch,
a zoning chapter that shows what each host's ports actually see on the array, and provisioning
tables in a fixed shape (array, host cluster, hosts, host sets, one presentation table).

The reference states configured state. Ours mixes state ("hosts on the array") with the run's change
record ("provisioning performed in this run", the command log). A customer document holds state.

## 2. Requirements

**R1 — Documents come from the step registry (per activity, never clubbed).** Each `StepDef` in
`domain/workflow.py` names the activity document it belongs to (`document`) and the chapters it
contributes (`chapters`). The pure function `documents_for(mode, selected_steps)` returns the
documents of a run, in registry order: one per distinct `document` of its enabled steps, whose
chapters are the union of those steps' chapters in canonical chapter order. Activities are never
combined into one `Full` document. When a run executes no stage-producing steps (`VERIFY_ONLY`),
`documents_for` emits live per-activity documents directly from the array (`initialisation`,
`discovery_zoning_provisioning`, and `replication` when live replication is present).

| Step | Document | Chapters |
|---|---|---|
| greenlake, cloudinit, dscc | initialisation | array configuration, inventory, health check, status at handover |
| discover | discovery_zoning_provisioning | array configuration, SAN fabric |
| ports | discovery_zoning_provisioning | array ports |
| zoning | discovery_zoning_provisioning | SAN fabric, zoning |
| provision | discovery_zoning_provisioning | storage provisioning, file service |
| snapshots | discovery_zoning_provisioning | snapshots |
| replicate | replication | replication |
| failover_test | replication | failover validation |
| migrate, verify, asbuilt | none | none |

**R2 — Pure customer-facing state on one HPE Graphik R4 template.** Every activity document uses
the bundled HPE Graphik A4 R4 template (`resources/asbuilt_template.dotx`) with its cover page,
header/footer disclosure, smart chapter page breaks, and legal statement. Customer documents hold
configured device state, operational runbooks, and validation results only — no `Full` combined
document, no `Change record` appendix, and no tool command logs or removal scripts. The legacy
route `GET /runs/{id}/asbuilt/download` remains for older runs and single-file callers.

**R3 — Every document starts with the same front matter**, before the template's Executive summary:
Document revision history (Project name, Document status, and a table: Change request #, Document
version, Date, Prepared / modified by, Reviewed by, Approved by, Section and text revised; one row:
V0.1, the generation date, "Generated from the configuration read from the devices"; names left blank
for the consultant), then Proprietary notice (HPE's standard text). The template's generic HPE prose
follows unchanged. Each document's cover title names its stage.

**R4 — A snapshot, then documents.** The step first reads every device once into an immutable
`AsBuiltSnapshot` (timestamped, secret-free, versioned), saves it as the run artifact
`asbuilt_snapshot`, and renders every document from it alone. Rendering touches no device, and the
same snapshot renders the same `word/document.xml` byte for byte (the generation time comes from the
snapshot, never the clock).

**R5 — Every cell states where it comes from:** the array CLI, a switch CLI, a host or vCenter read,
the workbook or step input, or blank for the customer to complete (rack, U location, cabling). Never
an invented value. A chapter whose data was not collected (no switch credentials, no discovery in the
run, a failed read) prints "Not collected in this run." with the reason, and adds a warning; it is
never silently left out of a stage document.

**R6 — Read-only.** Switch reads use the run's switch credentials (`switch_f1`, `switch_f2`) through
`BrocadeClient`, as the zoning check does. Two reads join `ALLOWED_READ`: `chassisshow` (the HPE serial
number, `Serial Num:` of the `CHASSIS/WWN` unit, and the factory serial) and `firmwareshow` (the FOS
version). No FOS command prints a model name; the Model cell is `Switch type <switchType>` from
`switchshow`, never a looked-up name. A switch that cannot be read costs its fabric's tables, not the
document.

**R7 — Array configuration (initialisation).** The template's Table 01 rows stay. Two styled rows
join them: Site (the workbook or step, placed before Name) and WWN (the array's node WWN from
`showport`, placed right after Serial No). Inventory, health check and status at handover are
unchanged (SPEC-026). License is left out: `showlicense` is not an allowed read.

**R8 — SAN fabric chapter (discovery and zoning).** First, the fabric cabling guidelines: HPE's
standard text, then the array's own FC ports grouped by fabric as the switches saw them (falling
back to discovery's parity label only for an unread fabric, noted as such; for example
"0:3:1, 0:3:3, 1:3:1 and 1:3:3 on Fabric A"). Then per fabric (A is the `switch_f1` switch, B the
`switch_f2` switch, starting on a new page):

* a vertical two-column switch table (`Field`, `Value`) with rows for Fabric, Switch name, Domain ID,
  Switch WWN, IP address, Model, Serial number, FOS version, Effective configuration (`switchshow`,
  `fabricshow`, `chassisshow`, `firmwareshow`);
* a port map: Port, Speed, State, Connected WWPN, Identified as. One row per switch port where the
  array or a host of this run (`in_run=True` from discovery) is logged in, and per online E-port.
  Local logins join `nsshow` PID[:4] to `switchshow` Address[:4] (never assuming port index equals
  area); in multi-switch fabrics, array and run-host logins on remote switches of the same fabric
  are added from `nscamshow` + `fabricshow` with `<switch name> port <Port Index>` in the Port
  column. Array FC-NVMe NPIV shadow entries are excluded (real host `NPIV Initiator` logins such as
  blade/Virtual Connect servers are kept). "Identified as": the array serial and port n:s:p (from
  the entry's port symbol), the host name (discovery), or for an E-port the remote switch name and WWN.

No rack, U location or cabling table: Fibre Channel reports no cabling.

**R9 — Zoning chapter (discovery and zoning).** (1) The zoning brief and rules: HPE's standard text.
(2) Naming reference: how the tool names aliases and zones (from `domain/zoning.py`'s naming, with an
example built from this run), and the array ports per fabric. (3) Hosts and the array ports they see:
Server, HBA, WWPN, Fabric, Alletra ports seen. Rows come from this array's `showhost -d` at generation
time: each WWPN of a host object, and each unclaimed login (`--`) whose WWPN a host of this run owns
(discovery), named from discovery. A login nobody in this run owns is left out. Ports are printed as
the array prints them (`0:3:1`). HBA is the adapter model where vCenter reported it, else blank.
(4) Observations, facts only: a WWPN that sees ports on one node only; a host whose WWPNs reach one
fabric only; a host of this run with no login. The chapter shows what is configured, even when it is
not HPE's recommended layout.

**R10 — Storage provisioning chapter.** In order: Array details (Name, Serial number, WWNN); Hosts
(Host ID, Host name, Serial number, Rack, U location; serial from discovery, rack and U blank);
Host details (ID, Host name, Persona, HBA WWPN; one row per WWPN); Host sets (ID, Host set name, Host
members; an empty table with "No host sets on the array." when there are none); Volumes (the current
volume table); Volume presentation (LUN ID, Volume or volume set, Host or host set, Size); Active paths
(as today). No application sets.

**R11 — Change record (Full only).** The run's own record moves here, each section with its current
title and content: SAN zoning designed in this run, Provisioning performed in this run, Device
fingerprints, Commands run on the array. No stage document holds a run section.

**R12 — Table captions** of every new table are numbered Word `SEQ Table` fields with their number
pre-filled, so the document reads right before Word updates its fields.

**R13 — The event and the page.** `AsBuiltResultData` gains `documents: list[AsBuiltDocument] = []`
(kind, title, file name, size); every other field keeps its meaning (ADR 0032). Stage documents are
saved as `asbuilt_docx.<kind>` and served at `GET /runs/{id}/asbuilt/{kind}/download`, named
`as-built-<serial>-<kind>.docx`. The page lists one download per document; a run made before this
change lists its single document.

**R14 — No customer data.** The reference as-built and the review transcript stay outside git. The
boilerplate is HPE's generic text only; a test fails when the bundled resources or a rendered document
hold a known customer identifier (checked by hash, so the identifiers are not in git either).

## 3. Acceptance

1. Per kind, the headings and table headers equal R3, R7–R11 (layout contract tests).
2. From the rack13 captures: every WWPN of the array and of the run's hosts that the switch shows is
   in the port map, no other WWPN is, NPIV shadows give no row, an E-port gives its remote switch;
   unclaimed logins of unknown WWPNs are not in the zoning table.
3. The run's command log after the step holds only reads; `chassisshow` and `firmwareshow` have
   allowlist tests.
4. Event and OpenAPI changes are additive; an old run's `asbuilt_docx` still downloads.
5. `init_walk_lab.py` stays at 112/0 (full) and 62/0 (initialisation only); `scripts/check.py` PASS
   with no ceiling raised.
6. The same snapshot renders byte-identical `word/document.xml`.
7. Rendered through Word to PDF: no "None", no `<placeholder>`, no table row split across pages.
8. Live on rack13 with SW-F1 and SW-F2 and the Windows host: the port map and zoning table equal a
   hand reading of `switchshow`, `nsshow` and `showhost -d`.
