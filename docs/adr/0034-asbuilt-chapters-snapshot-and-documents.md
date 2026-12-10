# ADR 0034 — As-built chapters, one snapshot, many documents

**Status:** accepted 2026-12-01 (owner's decision) · **Spec:** [SPEC-032](../specs/SPEC-032-per-stage-asbuilt.md) ·
**Applies:** [ADR 0025](0025-one-rule-for-ssh-writes.md) (no write is added), [ADR 0032](0032-typed-run-events-and-generated-frontend-types.md)
(additive event fields) · **Issue:** BL-67

## Context

`generate_asbuilt` fills one template from a 60-field `AsBuiltData` that mixes raw `show*` text, run
event payloads and parsed views, and appends every section in one fixed order. Splitting the document
by stage with that shape would mean a second and third copy of the ordering logic, each with its own
`if` per mode, and a document that cannot be rebuilt without reading the devices again.

## Decision

1. **Chapters.** A chapter is a key, a title, and one function `render(doc, snapshot, warnings)`
   in `application/documents/chapters/`. New chapters (front matter, SAN fabric, zoning, storage
   provisioning) build a typed view model from the snapshot and render it; the view model is what the
   oracle tests assert on. Existing chapters (handover, array ports, file service, replication,
   failover, snapshots) move behind the same interface with their output unchanged.
2. **Documents are chapter lists from the registry.** `StepDef.document` and `StepDef.chapters` in
   `domain/workflow.py` and the pure `documents_for` decide every document. Adding the replication
   rewrite later is a chapter change, not a framework change.
3. **One snapshot.** `AsBuiltSnapshot` (pydantic, frozen, `schema_version`) replaces `AsBuiltData`. The
   collectors (`application/documents/collect.py`) build it once from the array, the switches, the
   run's events and intent; it is saved as the `asbuilt_snapshot` artifact; rendering reads nothing
   else. It holds no credential.
4. **State and record apart.** Stage documents hold configured state only. The run's change record
   is the Full document's last appendix.
5. **Two switch reads join `BrocadeClient.ALLOWED_READ`:** `chassisshow` and `firmwareshow`. Both are
   `show` commands with no acting option; the client stays read-only. No array command is added.
6. **Compatibility.** The Full document keeps its artifact key and route. Stage documents add a key per
   kind and one route. `AsBuiltResultData.documents` is a new field with a default.

## Alternatives considered

* **A template engine (docxtpl) per document.** Adds a dependency and moves table logic into Word
  markup that tests cannot reach. Rejected.
* **FOS REST API for switch facts.** Gives the model name, but is a second transport with its own
  credentials and trust story. The SSH reads give everything else; the model is stated as the switch
  type. Revisit if the practice needs the marketing name.
* **Keep one document and add sections.** Does not give the customer the per-stage hand-over the
  practice uses. Rejected.

## Consequences

* The former monolithic `asbuilt.py` and `AsBuiltData` model have been deleted and replaced by
  `application/documents/collect.py`, `application/documents/snapshot.py`,
  `application/documents/chapters/` and `application/documents/compose.py`.
* Chapters come strictly from the step registry: optional chapters (replication, failover test,
  snapshots) appear only when their step is enabled in the run, not merely when a workbook tab is
  present.
* A run may hold up to five documents; the page lists each.
* Runs made before this change keep their one document; they have no snapshot.
