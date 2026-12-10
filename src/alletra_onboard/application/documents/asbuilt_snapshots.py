"""SPEC-023 R8 — Snapshots chapter (state-only configured schedules and snapshots read from the array).

Everything is read live from ``AsBuiltSnapshot.snapshots_view`` without tool-run command logs or
removal scripts.
"""

from __future__ import annotations

import structlog

from alletra_onboard.application.documents.asbuilt_docx import (
    add_h1,
    add_para,
    add_table,
    add_table_caption,
)
from alletra_onboard.application.documents.snapshot import AsBuiltSnapshot
from alletra_onboard.domain.snapshots import SnapshotArrayView, SnapshotRequest

_STATUS = {"active": "Active", "suspended": "Suspended"}
_log = structlog.get_logger(__name__)


def _view(data: AsBuiltSnapshot) -> SnapshotArrayView | None:
    view = data.snapshots_view
    if isinstance(view, SnapshotArrayView) and not view.read_error:
        return view
    return None


def _requests(data: AsBuiltSnapshot) -> list[SnapshotRequest]:
    out = []
    for row in data.snapshots_tab or []:
        try:
            out.append(SnapshotRequest.model_validate(row))
        except ValueError as exc:
            _log.debug("snapshot_row_unreadable", error=str(exc))
            continue
    return out


def _add_configured_policies(doc, data: AsBuiltSnapshot, view: SnapshotArrayView | None) -> None:
    requests = _requests(data)
    if not requests:
        return
    rows = []
    for request in requests:
        if not request.has_schedule:
            rows.append([request.source, "—", "Point-in-time snapshot", "—"])
            continue
        have = view.schedule(request.name) if view is not None else None
        if have is None:
            state = "Not on array" if view is not None else "Not read"
        else:
            state = _STATUS.get(have.status.lower(), have.status) + (
                f", next run {have.next_run}" if have.next_run != "--" else ""
            )
        rows.append([request.source, request.name, request.schedule_words(), state])
    add_table_caption(doc, "Snapshot protection policies")
    add_table(
        doc,
        ["Volume set or volume", "Schedule", "Retention and cadence", "Status"],
        rows,
        widths=[0.20, 0.20, 0.38, 0.22],
    )


def _add_array_schedules(doc, view: SnapshotArrayView | None) -> None:
    if view is None:
        add_para(doc, "Snapshot schedules could not be read from the array.")
        return
    if not view.schedules:
        add_para(doc, "No snapshot schedules are currently configured on the array (showsched).")
        return
    zone = f" Times are in the array time zone ({view.time_zone})." if view.time_zone else ""
    add_para(doc, f"Active and suspended snapshot schedules configured on the array (showsched).{zone}")
    add_table_caption(doc, "Snapshot schedules on the array")
    add_table(
        doc,
        ["Schedule", "Command", "Minute Hour Day Month Weekday", "Status", "Next run"],
        [
            [s.name, s.command, s.cron, _STATUS.get(s.status.lower(), s.status), s.next_run]
            for s in view.schedules
        ],
        widths=[0.16, 0.38, 0.16, 0.12, 0.18],
    )


def _add_current_snapshots(doc, view: SnapshotArrayView | None) -> None:
    if view is None:
        return
    snaps = [v for v in view.volumes if v.copy_of]
    if not snaps:
        return
    add_table_caption(doc, "Snapshots present on the array")
    add_table(
        doc,
        ["Snapshot", "Base volume", "Read-only", "Expiration"],
        [
            [s.name, s.copy_of or "—", "Yes" if s.read_only else "No", s.expires or "No expiry"]
            for s in snaps
        ],
        widths=[0.30, 0.26, 0.12, 0.32],
    )


def add_snapshots_section(doc, data: AsBuiltSnapshot, warnings: list[str]) -> None:
    add_h1(doc, "Snapshots")
    raw = data.snapshots_view
    if isinstance(raw, SnapshotArrayView) and raw.read_error:
        add_para(doc, f"Snapshot state could not be read from the array: {raw.read_error}")
        warnings.append(f"The snapshots section could not read the array ({raw.read_error}); its states are missing.")
    view = _view(data)
    _add_configured_policies(doc, data, view)
    _add_array_schedules(doc, view)
    _add_current_snapshots(doc, view)
