"""Status at handover chapter (SPEC-026 R4, R5, R8, R9 — preserved unchanged)."""

from __future__ import annotations

from datetime import UTC

from alletra_onboard.application.documents import handover
from alletra_onboard.application.documents.asbuilt_docx import (
    add_h1,
    add_para,
    add_table,
    read_failed,
)
from alletra_onboard.application.documents.chapters.base import Chapter
from alletra_onboard.application.documents.snapshot import AsBuiltSnapshot
from alletra_onboard.domain.asbuilt import CH_HANDOVER

HANDOVER_HEADING = "Array status at handover"

_SPACE_LINES = (
    ("Raw total", ("Raw Capacity", "Total")),
    ("Raw allocated", ("Raw Capacity", "Total", "Usable", "Allocated")),
    ("Raw free", ("Raw Capacity", "Total", "Usable", "Free")),
    ("Usable total", ("Usable Capacity", "Total")),
    ("Usable used", ("Usable Capacity", "Total", "Used")),
    ("Usable free", ("Usable Capacity", "Total", "Free")),
)
_YES_NO = {True: "Yes", False: "No", None: "unknown"}


def _add_handover_alerts(doc, errors: dict[str, str], reads, warnings: list[str]) -> None:
    add_para(doc, "Alerts", bold=True)
    if read_failed(doc, errors, handover.ALERTS, warnings):
        return
    alerts = reads.alerts
    add_para(doc, handover.alerts_verdict(alerts))
    if not alerts:
        return
    full, groups = handover.alert_table(alerts)
    offset = reads.offset
    if full:
        add_para(
            doc,
            "Major, Critical and Fatal alerts, newest first. Before this run: whether the alert first "
            "occurred before this run was created.",
        )
        add_table(
            doc,
            ["Id", "Severity", "Message code", "Message", "First occurred", "Latest", "Before this run"],
            [
                [
                    str(a.id), a.severity, a.message_code or "—", a.message, a.first_seen, a.time,
                    _YES_NO[handover.before_run(a, offset, reads.run_created_at)],
                ]
                for a in full
            ],
            widths=[0.05, 0.09, 0.10, 0.36, 0.15, 0.15, 0.10],
        )
        if offset is None:
            add_para(
                doc,
                "Before this run is unknown: the array's clock (showdate) could not be read, so its time "
                "zone is not known.",
            )
    if groups:
        add_para(doc, "The other new alerts, one row for each message code and severity.")
        add_table(
            doc,
            ["Severity", "Message code", "Alerts", "First occurred", "Latest", "Sample message"],
            [
                [g.severity, g.message_code or "—", str(g.count), g.first_seen, g.latest, g.sample]
                for g in groups
            ],
            widths=[0.10, 0.11, 0.07, 0.16, 0.16, 0.40],
        )
    add_para(
        doc,
        "The full list is on the array: showalert -d. Once the cause of an alert is dealt with, setalert or "
        "removealert on the array acknowledges or removes it; the tool runs neither.",
    )
    for a in full:
        warnings.append(
            f"The array has a new {a.severity} alert {a.id} (first occurred {a.first_seen}): "
            f"{a.message.rstrip('.')}. Check whether it still applies before you send the document."
        )


def _add_handover_capacity(doc, errors: dict[str, str], reads, warnings: list[str]) -> None:
    add_para(doc, "Capacity", bold=True)
    if read_failed(doc, errors, handover.SPACE, warnings):
        return
    rows = []
    for label, (section, *path) in _SPACE_LINES:
        line = reads.space.get(section, *path)
        mib = reads.space.mib(section, *path)
        rows.append([label, "—" if mib is None else f"{handover.tib(mib):.1f}", line.text if line else "not printed"])
    add_para(doc, "From showsys -space: in TiB with one decimal, and the array's own figure in MiB beside it.")
    add_table(doc, ["Capacity", "TiB", "MiB, as the array prints it"], rows, widths=[0.40, 0.20, 0.40])
    if reads.space.reduction:
        add_para(doc, f"Data reduction: {reads.space.reduction} (the array's ratio).")


def render_handover(doc, snapshot: AsBuiltSnapshot, warnings: list[str]) -> None:
    if (read_at := snapshot.handover_read_at) is None:
        return
    reads = handover.read_from(snapshot)
    errors = {**reads.errors, **snapshot.read_errors}
    add_h1(doc, HANDOVER_HEADING)
    add_para(
        doc,
        "What the array reported about itself when this document was generated: its new alerts and its "
        "capacity in use. Reading it changed nothing on the array.",
    )
    _add_handover_alerts(doc, errors, reads, warnings)
    _add_handover_capacity(doc, errors, reads, warnings)
    clock_error = errors.get(handover.CLOCK)
    if clock_error is not None:
        add_para(doc, f"`{handover.CLOCK}` could not be read: {clock_error}")
        warnings.append(
            f"`{handover.CLOCK}` could not be read ({clock_error}); whether each alert came before "
            "this run is unknown."
        )
    read_at = read_at.astimezone(UTC) if read_at.tzinfo else read_at
    line = f"This section was read from the array at {read_at:%Y-%m-%d %H:%M} UTC"
    if reads.offset is not None:
        local = read_at.replace(tzinfo=None) + reads.offset
        line += f" ({local:%Y-%m-%d %H:%M} on the array's clock, {handover.offset_text(reads.offset)})"
    add_para(doc, line + ".")
    add_para(doc, handover.cloud_line(reads.alerts))


HANDOVER_CHAPTER = Chapter(
    key=CH_HANDOVER,
    title=HANDOVER_HEADING,
    render=render_handover,
)
