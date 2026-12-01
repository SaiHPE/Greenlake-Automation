"""Change record appendix (Full document only, SPEC-032 R11)."""

from __future__ import annotations

from collections import OrderedDict

from alletra_onboard.application.documents.asbuilt_docx import (
    add_h1,
    add_h2,
    add_mono,
    add_para,
    add_table,
    format_when,
)
from alletra_onboard.application.documents.asbuilt_network import add_zoning_section
from alletra_onboard.application.documents.asbuilt_snapshots import snapshot_removal_items
from alletra_onboard.application.documents.chapters.base import Chapter
from alletra_onboard.application.documents.snapshot import AsBuiltSnapshot
from alletra_onboard.domain.asbuilt import CH_CHANGE_RECORD
from alletra_onboard.domain.shared import REMOVAL_ORDER

_OUTCOME_LABEL = {"created": "Created", "updated": "Updated", "exists": "Already existed", "failed": "Failed"}
_VERDICT_LABEL = {"live": "Live", "partial": "Partial", "no_path": "No path"}
_DEVICE_LABEL = {"array": "Array", "switch": "SAN switch", "Linux host": "Linux host", "vCenter": "vCenter"}
_TRANSPORT_LABEL = {
    "ssh": "CLI (SSH)", "wsapi": "WSAPI", "fos": "switch (SSH)", "vcenter": "vCenter",
    "host-ssh": "Linux host (SSH)", "winrm": "Windows host (WinRM)", "greenlake": "GreenLake API",
}


def _removal_lines(items: list[dict]) -> list[str]:
    out: list[str] = []
    for item in sorted(items, key=lambda i: REMOVAL_ORDER.get(i.get("kind", ""), 9)):
        cmd = item.get("command", "")
        if cmd and cmd not in out:
            out.append(cmd)
    return out


def _add_provisioning_record(doc, data: AsBuiltSnapshot) -> None:
    add_h2(doc, "Provisioning performed in this run")
    result = data.provisioning_result
    if not result:
        add_para(
            doc,
            "A plan was built but not applied." if data.provisioning_plan
            else "This run did not include the provisioning step.",
        )
        return
    when = f" at {format_when(data.provisioning_applied_at)}" if data.provisioning_applied_at else ""
    add_para(
        doc,
        f"Objects the tool created or found on the array{when}. 'Already existed' means the object "
        "was there and matched; 'Updated' means members, WWNs or iSCSI names were added, nothing removed.",
    )
    outcomes = result.get("outcomes", [])
    if outcomes:
        add_table(
            doc,
            ["Kind", "Name", "Result", "Detail"],
            [
                [
                    str(o.get("kind", "")), str(o.get("name", "")),
                    str(_OUTCOME_LABEL.get(o.get("status", ""), o.get("status", ""))),
                    str(o.get("detail") or "—"),
                ]
                for o in outcomes
            ],
            widths=[0.10, 0.30, 0.18, 0.42],
        )
    if result.get("error"):
        add_para(doc, f"Provisioning stopped with an error: {result['error']}")
    add_para(doc, "To remove what this run created", bold=True)
    snapshot_items: list[dict] = snapshot_removal_items(data) if data.snapshots_tab is not None else []
    removal_lines = _removal_lines(snapshot_items + (data.provisioning_removals or result.get("removals") or []))
    if removal_lines:
        add_para(
            doc,
            "The undo for exactly the objects this run created, in dependency order ("
            + ("snapshot schedules, snapshots, " if snapshot_items else "")
            + "exports, VV sets, volumes, host sets, hosts). Objects that existed before the run are not "
            "listed. Review before pasting; the tool never runs these.",
        )
        add_mono(doc, removal_lines)
    else:
        add_para(doc, "Nothing — this run created no objects.")
    add_para(doc, "Path verification", bold=True)
    paths = data.path_verification
    if not paths:
        add_para(doc, "Path verification was not run.")
        return
    if paths.get("error"):
        add_para(doc, f"Path verification failed: {paths['error']}")
        return
    hosts = paths.get("hosts", [])
    if hosts:
        add_table(
            doc,
            ["Host", "Verdict", "Array view", "ESXi view"],
            [
                [
                    str(h.get("host", "")),
                    str(_VERDICT_LABEL.get(h.get("verdict", ""), h.get("verdict", ""))),
                    str(h.get("detail", "")),
                    str(h.get("esxi_note") or "not read"),
                ]
                for h in hosts
            ],
            widths=[0.20, 0.12, 0.38, 0.30],
        )
    else:
        add_para(doc, "No target hosts to verify.")


def _add_device_fingerprints(doc, data: AsBuiltSnapshot) -> None:
    add_h2(doc, "Device fingerprints")
    add_para(
        doc,
        "The tool trusted each device below the first time this run connected to it, and checked the "
        "same key on every later connection. Compare each fingerprint with the one the device's own "
        "console shows.",
    )
    rows = []
    for d in data.trusted_devices:
        port = d.get("port")
        address = d.get("host", "") if port in (22, 443) else f"{d.get('host', '')}:{port}"
        key = f"SSH host key ({d.get('key_type', '')})" if d.get("kind") == "ssh" else "TLS certificate"
        how = "Again, by the operator" if d.get("how") == "retrusted" else "First contact"
        trusted = f"{how}, {format_when(str(d.get('trusted_at') or ''))}"
        if d.get("refused_fingerprint"):
            trusted += (
                f". Later presented {d['refused_fingerprint']}, which was refused "
                f"({format_when(str(d.get('refused_at') or ''))})"
            )
        rows.append([
            _DEVICE_LABEL.get(d.get("device", ""), d.get("device", "")),
            address, key, d.get("fingerprint", ""), trusted,
        ])
    add_table(doc, ["Device", "Address", "Key", "SHA-256 fingerprint", "Trusted"], rows)


def _add_commands_appendix(doc, data: AsBuiltSnapshot) -> None:
    add_h2(doc, "Commands run on the array")
    writes = [c for c in data.commands if c.get("write")]
    reads = [c for c in data.commands if not c.get("write")]
    add_para(
        doc,
        f"The tool recorded every command it sent for this run as it ran, to the array and to any "
        f"switch, vCenter, host or GreenLake service it reached: {len(writes)} change(s) and "
        f"{len(reads)} read-only command(s). The full output of each is in the run's command log "
        "(the app's console, Download .txt).",
    )
    if writes:
        add_para(doc, "Changes", bold=True)
        add_table(
            doc,
            ["Time", "Device", "Via", "Call", "Result"],
            [
                [
                    format_when(c.get("at", "")), str(c.get("target", "")),
                    str(_TRANSPORT_LABEL.get(c.get("transport", ""), c.get("transport", ""))),
                    str(c.get("command", ""))[:160], str(c.get("result", ""))[:120],
                ]
                for c in writes
            ],
        )
    else:
        add_para(doc, "No change was made to any array by this run.")
    counted: OrderedDict[tuple[str, str, str], int] = OrderedDict()
    for c in reads:
        key = (c.get("target", ""), c.get("transport", ""), c.get("command", "")[:120])
        counted[key] = counted.get(key, 0) + 1
    if counted:
        add_para(doc, "Read-only commands", bold=True)
        add_table(
            doc,
            ["Device", "Via", "Command", "Times"],
            [[t, _TRANSPORT_LABEL.get(v, v), cmd, str(n)] for (t, v, cmd), n in counted.items()],
        )


def render_change_record(doc, snapshot: AsBuiltSnapshot, _warnings: list[str]) -> None:
    add_h1(doc, "Change record")
    add_zoning_section(doc, snapshot, heading_level=2)
    _add_provisioning_record(doc, snapshot)
    if snapshot.trusted_devices:
        _add_device_fingerprints(doc, snapshot)
    if snapshot.commands:
        _add_commands_appendix(doc, snapshot)


CHANGE_RECORD_CHAPTER = Chapter(
    key=CH_CHANGE_RECORD,
    title="Change record",
    render=render_change_record,
)
