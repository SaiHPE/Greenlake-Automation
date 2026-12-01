"""Existing chapters wrapped behind the Chapter interface with identical output."""

from __future__ import annotations

from alletra_onboard.application.documents.asbuilt_docx import (
    add_h1,
    add_mono,
    add_para,
    add_table,
    format_when,
)
from alletra_onboard.application.documents.asbuilt_network import (
    add_iscsi_network_section,
    add_peer_ports_section,
)
from alletra_onboard.application.documents.asbuilt_replication import add_replication_section
from alletra_onboard.application.documents.asbuilt_snapshots import add_snapshots_section
from alletra_onboard.application.documents.chapters.base import Chapter
from alletra_onboard.application.documents.snapshot import AsBuiltSnapshot
from alletra_onboard.domain.asbuilt import (
    CH_ARRAY_PORTS,
    CH_FAILOVER,
    CH_FILE_SERVICE,
    CH_REPLICATION,
    CH_SNAPSHOTS,
)
from alletra_onboard.domain.unified_file import NODE_RUNNING

# ------------------------------------------------------------------ array_ports (SPEC-024, SPEC-025)

def render_array_ports(doc, snapshot: AsBuiltSnapshot, warnings: list[str]) -> None:
    add_iscsi_network_section(doc, snapshot, warnings)
    add_peer_ports_section(doc, snapshot, warnings)


# ------------------------------------------------------------------ file_service (SPEC-028 R3)

def _size(mib: int) -> str:
    if mib >= 1024 * 1024:
        return f"{mib / (1024 * 1024):.1f} TiB"
    return f"{mib / 1024:.1f} GiB".replace(".0 GiB", " GiB")


def _state(state: str) -> str:
    return state.removeprefix("STATE_").replace("_", " ").lower()


def _add_file_service_summary(doc, report, warnings: list[str]) -> None:
    for note in report.notes:
        add_para(doc, note)
    service = report.service
    if service is None:
        reason = report.notes[0] if report.notes else "the file service was not read"
        warnings.append(f"The File service section lists only the File ports: {reason}")
        return
    running = sum(1 for n in service.nodes if n.status == NODE_RUNNING)
    line = (
        f"File service: on, running on {running} of {len(service.nodes)} nodes."
        if service.enabled else "File service: off."
    )
    cap = service.capacity
    if cap is not None:
        line += (
            f" Capacity for file: {_size(cap.total)}, {_size(cap.used)} used, "
            f"{_size(cap.available)} available."
        )
    add_para(doc, line)


def _add_file_systems(doc, report) -> None:
    add_para(doc, "File systems", bold=True)
    if report.file_systems:
        add_table(
            doc,
            ["File system", "Size", "Data reduction", "Shares", "Owner node", "State"],
            [
                [
                    fs.name, _size(fs.size_mib), "Yes" if fs.reduce else "No",
                    str(fs.share_count), str(fs.owner_node), _state(fs.state),
                ]
                for fs in report.file_systems
            ],
        )
    else:
        add_para(doc, "The array has no file systems.")


def _add_file_shares(doc, report) -> None:
    add_para(doc, "Shares", bold=True)
    if report.shares:
        rows = []
        for share in report.shares:
            clients = report.clients_of(share)
            rows.append([
                share.name, share.file_system, share.client_group,
                "\n".join(" ".join(x for x in (c.address, c.access, c.options) if x) for c in clients) or "—",
                f"{share.host_ip}:{share.mount_path}" if share.host_ip else share.mount_path,
                ", ".join(share.protocols) or "—", _state(share.state),
            ])
        add_table(doc, ["Share", "File system", "Client group", "Clients", "Mount", "Protocol", "State"], rows)
        add_para(
            doc,
            "A share's clients are its client group's. A client of * is any host that can reach the File ports.",
        )
    else:
        add_para(doc, "The array has no shares.")


def render_file_service(doc, snapshot: AsBuiltSnapshot, warnings: list[str]) -> None:
    if snapshot.file_read_error:
        add_h1(doc, "File service")
        add_para(doc, f"The file side could not be read: {snapshot.file_read_error}")
        warnings.append(
            f"The file side could not be read ({snapshot.file_read_error}); the File service section is empty."
        )
        return
    report = snapshot.file_report
    if report is None:
        return
    add_h1(doc, "File service")
    add_para(
        doc,
        "The array's NFS file service, its File ports, file systems and shares, as read from the "
        "array when this document was made. This run changed nothing on the file side.",
    )
    _add_file_service_summary(doc, report, warnings)
    add_para(doc, "File ports", bold=True)
    if snapshot.file_ports:
        add_table(
            doc,
            ["Port", "Address", "Gateway", "VLAN", "MTU", "Link"],
            [
                [
                    p.label, f"{p.address}/{p.prefix_len}" if p.address else "—", p.gateway or "—",
                    p.vlan or "—", p.mtu or "—",
                    f"{p.link} ({p.link_state})" if p.link else p.link_state or "—",
                ]
                for p in snapshot.file_ports
            ],
        )
    else:
        add_para(doc, "The array has no File ports.")
    if report.service is None:
        return
    _add_file_systems(doc, report)
    _add_file_shares(doc, report)


# ------------------------------------------------------------------ replication & failover (SPEC-018)

_FAILOVER_RESULT = {"passed": "Passed", "failed": "Failed", "aborted": "Not started"}
_FAILOVER_OUTCOME = {"ok": "OK", "failed": "Failed", "skipped": "Skipped", "pending": "—"}


def _side_text(side: dict | None) -> str:
    if not side:
        return "—"
    if not side.get("present", True):
        return "not on the array"
    bits = [f"{side.get('role', '')}/{side.get('status', '')}", f"{side.get('synced', 0)}/{side.get('volumes', 0)} Synced"]
    last = side.get("last_sync")
    if last and last != "NA":
        bits.append(f"last sync {last}")
    return " · ".join(bits)


def _add_failover_timing(doc, rec: dict) -> None:
    bits = []
    if rec.get("time_to_failover_s") is not None:
        bits.append(f"the peer took over (Primary-Rev) {rec['time_to_failover_s']:g} s after the failover was issued")
    if rec.get("time_to_synced_s") is not None:
        bits.append(f"every volume was Synced again {rec['time_to_synced_s']:g} s after the recover")
    if bits:
        add_para(doc, "Measured: " + "; ".join(bits) + ".")


def _failover_step_rows(rec: dict) -> list[list[str]]:
    rows = []
    for s in rec.get("steps", []):
        when = format_when(s.get("started_at", "")) if s.get("started_at") else "—"
        secs = f"{s['seconds']:g} s" if s.get("seconds") is not None else "—"
        rows.append([
            str(s.get("seq", "")), s.get("title", ""), s.get("where", "-"), s.get("cli") or s.get("action") or "—",
            when, secs, _side_text(s.get("primary")), _side_text(s.get("peer")),
            _FAILOVER_OUTCOME.get(s.get("outcome", ""), s.get("outcome", "")),
        ])
    return rows


def _add_failover_outcome(doc, result: str, rec: dict) -> None:
    if result == "passed":
        add_para(
            doc,
            "The group ended the test in its starting state: Primary and Started on this array, Secondary and Started "
            "on the peer, every volume Synced.",
        )
        return
    if rec.get("error"):
        add_para(doc, f"Stopped: {rec['error']}")
    if rec.get("observed_state"):
        add_para(doc, f"Observed when it stopped: {rec['observed_state']}")
    if rec.get("recovery_action"):
        add_para(doc, "The documented way back to the normal state (not run by the tool):", bold=True)
        add_mono(doc, [rec["recovery_action"]])


def render_replication(doc, snapshot: AsBuiltSnapshot, warnings: list[str]) -> None:
    if snapshot.replication_tab is None and snapshot.replication_primary is None:
        add_h1(doc, "Replication")
        add_para(doc, "Not collected in this run. No replication configuration was collected in this run.")
        warnings.append("Replication data was not collected in this run.")
        return
    add_replication_section(doc, snapshot, warnings)


def render_failover(doc, snapshot: AsBuiltSnapshot, warnings: list[str]) -> None:
    if snapshot.replication_tab is None and snapshot.failover_record is None:
        add_h1(doc, "Failover test")
        add_para(doc, "Not collected in this run. No failover test data was collected in this run.")
        warnings.append("Failover test data was not collected in this run.")
        return
    add_h1(doc, "Failover test")
    rec = snapshot.failover_record
    if not rec:
        add_para(doc, "The failover test was not run in this run.")
        return
    result = str(rec.get("result", ""))
    label = _FAILOVER_RESULT.get(result, result)
    if result == "failed" and rec.get("failed_step") is not None:
        label += f" at step {rec['failed_step']}"
    mode = rec.get("mode") or "—"
    add_para(doc, f"Result: {label}.", bold=True)
    add_para(
        doc,
        f"Group {rec.get('group', '')} ({mode}) on {rec.get('primary_array', 'this array')} (P), named "
        f"{rec.get('peer_group') or '—'} on {rec.get('peer_array', 'the peer')} (S). Started "
        f"{format_when(rec.get('started_at', ''))}, ended {format_when(rec.get('ended_at', ''))}. "
        "Each role change is the array's own disaster-recovery action over WSAPI; "
        "both arrays were read after every step.",
    )
    _add_failover_timing(doc, rec)
    if mode == "async":
        add_para(
            doc,
            "Data-loss bound (async): " + (rec.get("data_loss_bound") or "not recorded") + ". Writes after that sync and "
            "before the failover would not have reached the peer.",
        )
    rows = _failover_step_rows(rec)
    if rows:
        add_table(
            doc,
            ["#", "Step", "On", "Command (CLI equivalent)", "Started", "Took", "P after", "S after", "Outcome"],
            rows,
            widths=[0.03, 0.14, 0.04, 0.22, 0.11, 0.06, 0.16, 0.16, 0.08],
        )
    _add_failover_outcome(doc, result, rec)


# ------------------------------------------------------------------ snapshots (SPEC-023)

def render_snapshots(doc, snapshot: AsBuiltSnapshot, warnings: list[str]) -> None:
    if snapshot.snapshots_tab is None and snapshot.snapshots_view is None:
        add_h1(doc, "Snapshots")
        add_para(doc, "Not collected in this run. No snapshot configuration was collected in this run.")
        warnings.append("Snapshot data was not collected in this run.")
        return
    add_snapshots_section(doc, snapshot, warnings)


ARRAY_PORTS_CHAPTER = Chapter(key=CH_ARRAY_PORTS, title="Array ports", render=render_array_ports)
FILE_SERVICE_CHAPTER = Chapter(key=CH_FILE_SERVICE, title="File service", render=render_file_service)
REPLICATION_CHAPTER = Chapter(key=CH_REPLICATION, title="Replication", render=render_replication)
FAILOVER_CHAPTER = Chapter(key=CH_FAILOVER, title="Failover test", render=render_failover)
SNAPSHOTS_CHAPTER = Chapter(key=CH_SNAPSHOTS, title="Snapshots", render=render_snapshots)
