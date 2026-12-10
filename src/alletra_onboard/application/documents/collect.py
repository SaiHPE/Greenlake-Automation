"""Read-only collectors that build an `AsBuiltSnapshot` once per generation (ADR 0034).

Reads the array over SSH, the fabric switches over SSH (`BrocadeClient`), the file side over
WSAPI v3 (when present), replication/snapshots views (when configured), and replays the run's
events and command log. Validates the result once into a frozen, secret-free `AsBuiltSnapshot`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType, SimpleNamespace
from typing import Any

from alletra_onboard.application.documents import handover
from alletra_onboard.application.documents.asbuilt_parse import parse_asbuilt_fields
from alletra_onboard.application.documents.asbuilt_replication import rc_group_names
from alletra_onboard.application.documents.snapshot import AsBuiltSnapshot, SwitchRead
from alletra_onboard.application.provisioning.clients import (
    make_array_cli,
    make_brocade,
    make_wsapi_v3,
)
from alletra_onboard.application.replication import read as replication_read
from alletra_onboard.application.snapshots import read as snapshots_read
from alletra_onboard.application.unified_file import read as file_read
from alletra_onboard.domain.discovery import EthernetPort
from alletra_onboard.domain.errors import DeviceError
from alletra_onboard.domain.models import ArrayWorkItem, RunRecord
from alletra_onboard.domain.provisioning import ProvisioningIntent
from alletra_onboard.domain.replication import ReplicationIntent
from alletra_onboard.domain.shared import EndpointCreds
from alletra_onboard.domain.trust import DevicePinInfo
from alletra_onboard.domain.unified_file import FileReport

# Read-only array reads whose section markers `parse_asbuilt_fields` expects.
ASBUILT_COMMANDS: tuple[str, ...] = (
    "shownode", "showcage", "showsys -d", "shownet", "showversion",
    "showpd", "showcpg", "showport", "showport -par",
    "showinventory -csvtable", "checkhealth -svc -detail",
)

# SPEC-002 array sections: snapshot field -> the read that fills it. Each runs in its own try so
# one failing listing costs one section, not the document.
ASBUILT_LISTINGS: tuple[tuple[str, str], ...] = (
    ("showhost_d", "showhost -d"),
    ("showhostset", "showhostset"),
    ("showvv", "showvv"),
    # `showvv -listcols` on OS 10.5.55 (rack13arcus, 2026-09-13) names the column CPG; UsrCPG/SnpCPG
    # are rejected ("Invalid columns specified"). Header-driven parsing accepts either spelling.
    ("showvv_cpg", "showvv -showcols Id,Name,Prov,Type,CPG,VSize_MB"),
    ("showvvset", "showvvset"),
    ("showvlun_t", "showvlun -t"),
    ("showvlun_a", "showvlun -a"),
    # SPEC-024 R7: the VLAN-tagged iSCSI addresses
    ("showport_iscsivlans", "showport -iscsivlans"),
    # SPEC-025 R9: the array's own listing of its peer ports
    ("showport_peer", "showport -peer"),
)

# Read-only Brocade FOS switch reads for the SAN fabric chapter (SPEC-032 R6, R8).
SWITCH_COMMANDS: tuple[str, ...] = (
    "switchshow", "nsshow", "nscamshow", "fabricshow", "chassisshow", "firmwareshow",
)

# Run event type -> (snapshot field, payload key). The latest event of each type wins.
ASBUILT_RECORDS: Mapping[str, tuple[str, str | None]] = MappingProxyType({
    "discover.completed": ("discovery", "report"),
    "ports.iscsi.applied": ("iscsi_apply", "result"),
    "ports.iscsi.apply.failed": ("iscsi_apply", "result"),
    "zoning.plan": ("zoning_plan", "plan"),
    "zoning.previewed": ("zoning_report", "report"),
    "zoning.proper": ("zoning_report", "report"),
    "zoning.rendered": ("zoning_rendered", None),
    "zoning.applied": ("zoning_apply", "result"),
    "zoning.apply.failed": ("zoning_apply", "result"),
    "storage.previewed": ("provisioning_plan", "plan"),
    "storage.applied": ("provisioning_result", "result"),
    "storage.apply.failed": ("provisioning_result", "result"),
    "storage.paths.verified": ("path_verification", "verification"),
    "replication.previewed": ("replication_plan", "plan"),
    "replication.applied": ("replication_result", "result"),
    "replication.apply.failed": ("replication_result", "result"),
    "replication.link_checked": ("link_check", "link_check"),
    "replication.link_check.failed": ("link_check", "link_check"),
    "failover.completed": ("failover_record", "record"),
    "failover.failed": ("failover_record", "record"),
    "snapshots.previewed": ("snapshots_plan", "plan"),
    "snapshots.applied": ("snapshots_result", "result"),
    "snapshots.apply.failed": ("snapshots_result", "result"),
})

_NO_SWITCH_CREDS = "No switch credentials in this run"


@dataclass(frozen=True)
class CollectorClients:
    """Injectable read-only factories used by `collect_snapshot`."""

    array_cli: Callable | None = None
    brocade: Callable | None = None
    wsapi_v3: Callable | None = None
    read_file: Callable = file_read.read_array_file
    read_replication: Callable = replication_read.read_array
    read_replication_details: Callable = replication_read.read_group_details
    read_snapshots: Callable = snapshots_read.read_array


@dataclass(frozen=True)
class OperatorOverrides:
    """Step-screen text fields that override the workbook's metadata."""

    customer: str = ""
    site: str = ""
    application_workload: str = ""
    purpose: str = ""


def _format_ts(ts: Any) -> str:
    return ts.isoformat() if hasattr(ts, "isoformat") else str(ts)


def _record_ports_event(ev: dict[str, Any], raw: dict[str, Any], peer_sets: dict[str, dict]) -> None:
    peer = ev.get("peer") or {}
    for action in (peer.get("plan") or {}).get("actions") or []:
        if action.get("state") == "create" and action.get("nsp") not in peer_sets:
            peer_sets[action.get("nsp")] = action
    if peer.get("result"):
        raw["peer_ports_result"] = peer["result"]
    plan = (ev.get("iscsi") or {}).get("plan") or {}
    set_up: list[tuple[str, int]] = raw["iscsi_set_up_in_run"]
    for action in plan.get("actions") or []:
        key = (action.get("nsp", ""), action.get("vlan_id"))
        if action.get("state") == "create" and key not in set_up:
            set_up.append(key)


def _record_iscsi_apply(ev: dict[str, Any], raw: dict[str, Any]) -> None:
    res = ev.get("result") or {}
    raw["iscsi_applies"].append(res)
    set_up: list[tuple[str, int]] = raw["iscsi_set_up_in_run"]
    for outcome in res.get("outcomes") or []:
        key = (outcome.get("nsp", ""), outcome.get("vlan_id"))
        if outcome.get("status") == "created" and key not in set_up:
            set_up.append(key)


def _record_apply_event(
    etype: str, ev: dict[str, Any], raw: dict[str, Any],
    last_rc_plan: dict | None, last_snap_plan: dict | None,
) -> tuple[dict | None, dict | None]:
    if etype in ("ports.iscsi.applied", "ports.iscsi.apply.failed"):
        _record_iscsi_apply(ev, raw)
    elif etype in ("zoning.applied", "zoning.apply.failed"):
        raw["zoning_applies"].append(ev.get("result") or {})
    elif etype in ("storage.applied", "storage.apply.failed"):
        raw["provisioning_removals"].extend((ev.get("result") or {}).get("removals") or [])
    elif etype == "replication.previewed":
        last_rc_plan = ev.get("plan")
        if ev.get("report") is not None:
            raw["replication_report"] = ev["report"]
    elif etype in ("replication.applied", "replication.apply.failed"):
        raw["replication_applies"].append({"plan": last_rc_plan, "result": ev.get("result") or {}})
    elif etype == "snapshots.previewed":
        last_snap_plan = ev.get("plan")
    elif etype in ("snapshots.applied", "snapshots.apply.failed"):
        raw["snapshots_applies"].append({"plan": last_snap_plan, "result": ev.get("result") or {}})
    return last_rc_plan, last_snap_plan


def _finalize_run_records(
    raw: dict[str, Any], peer_sets: dict[str, dict], seen: dict[str, datetime],
) -> None:
    if peer_sets:
        raw["peer_ports_plan"] = {"actions": list(peer_sets.values())}
    for entry in reversed(raw["replication_applies"]):
        for key, target_key in (("removals_a", "replication_removals_a"), ("removals_b", "replication_removals_b")):
            merged: list[str] = raw[target_key]
            merged.extend(line for line in entry["result"].get(key) or [] if line not in merged)
    if "provisioning_result" in seen:
        raw["provisioning_applied_at"] = _format_ts(seen["provisioning_result"])
    if "replication_result" in seen:
        raw["replication_applied_at"] = _format_ts(seen["replication_result"])
    if "snapshots_result" in seen:
        raw["snapshots_applied_at"] = _format_ts(seen["snapshots_result"])


def collect_run_records(events_list: Iterable[Any], commands_list: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Collect the run-event and command-log fields for `AsBuiltSnapshot`."""
    raw: dict[str, Any] = {
        "zoning_applies": [],
        "provisioning_removals": [],
        "replication_removals_a": [],
        "replication_removals_b": [],
        "replication_applies": [],
        "snapshots_applies": [],
        "iscsi_set_up_in_run": [],
        "iscsi_applies": [],
    }
    seen: dict[str, datetime] = {}
    peer_sets: dict[str, dict] = {}
    last_rc_plan: dict | None = None
    last_snap_plan: dict | None = None
    for event in events_list:
        if event.event_type in ("ports.previewed", "ports.completed"):
            _record_ports_event(event.data, raw, peer_sets)
        else:
            last_rc_plan, last_snap_plan = _record_apply_event(
                event.event_type, event.data, raw, last_rc_plan, last_snap_plan,
            )
        target = ASBUILT_RECORDS.get(event.event_type)
        if target is None:
            continue
        attr, key = target
        payload = event.data if key is None else event.data.get(key)
        if payload is None:
            continue
        raw[attr] = payload
        seen[attr] = event.created_at
    _finalize_run_records(raw, peer_sets, seen)
    raw["commands"] = [{k: v for k, v in c.items() if k != "output"} for c in commands_list]
    return raw


def collect_file(
    cli: Any, creds: EndpointCreds, *,
    read_file: Callable = file_read.read_array_file,
    wsapi_v3_factory: Callable = make_wsapi_v3,
) -> tuple[list[EthernetPort], FileReport | None, str]:
    """Read the file side over the open SSH session + one WSAPI v3 session; errors stay local."""
    try:
        ports, report = read_file(cli, wsapi_v3_factory(creds))
    except (DeviceError, RuntimeError, ValueError, OSError) as exc:
        return [], None, f"{type(exc).__name__}: {exc}"
    return ports, report, ""


def _read_pairs(cli: Any, raw: dict[str, Any], pairs: tuple[tuple[str, str], ...]) -> None:
    errors: dict[str, str] = raw.setdefault("read_errors", {})
    for attr, cmd in pairs:
        try:
            raw[attr] = cli.run(cmd)
        except DeviceError as exc:
            errors[cmd] = f"{type(exc).__name__}: {exc}"


def collect_array(creds: EndpointCreds, clients: CollectorClients | None = None) -> dict[str, Any]:
    """Read the array over one read-only SSH session and return snapshot fields."""
    deps = clients or CollectorClients()
    array_cli = deps.array_cli or make_array_cli
    wsapi_v3 = deps.wsapi_v3 or make_wsapi_v3
    lines: list[str] = []
    outputs: dict[str, str] = {}
    with array_cli(creds) as cli:
        for cmd in ASBUILT_COMMANDS:
            outputs[cmd] = cli.run(cmd)
            lines.append(f"===== $ {cmd} =====")
            lines.append(outputs[cmd])
        raw = parse_asbuilt_fields("\n".join(lines))
        raw["showport"] = outputs.get("showport", "")
        raw["read_errors"] = {}
        _read_pairs(cli, raw, ASBUILT_LISTINGS)
        file_ports, file_report, file_err = collect_file(
            cli, creds, read_file=deps.read_file, wsapi_v3_factory=wsapi_v3,
        )
        raw["file_ports"] = file_ports
        raw["file_report"] = file_report
        raw["file_read_error"] = file_err
        raw["handover_read_at"] = datetime.now(UTC)
        _read_pairs(cli, raw, handover.READS)
    return raw


def _has_switch_creds(creds: EndpointCreds | None) -> bool:
    return bool(
        creds is not None
        and creds.host.strip()
        and creds.username.strip()
        and creds.password.get_secret_value(),
    )


def _read_one_switch(label: str, creds: EndpointCreds | None, brocade_factory: Callable) -> SwitchRead:
    if not _has_switch_creds(creds):
        return SwitchRead(label=label, host=creds.host if creds else "", read_error=_NO_SWITCH_CREDS)
    assert creds is not None
    try:
        with brocade_factory(creds) as switch:
            outputs = {cmd: switch.read(cmd) for cmd in SWITCH_COMMANDS}
        return SwitchRead(label=label, host=creds.host, outputs=outputs)
    except (DeviceError, RuntimeError, ValueError, OSError) as exc:
        return SwitchRead(label=label, host=creds.host, read_error=str(exc))


def collect_switches(
    intent: ProvisioningIntent | None, *, brocade_factory: Callable | None = None,
) -> dict[str, SwitchRead]:
    """Read fabric A (`switch_f1`) and fabric B (`switch_f2`) switches read-only. Never raises."""
    factory = brocade_factory or make_brocade
    f1 = intent.switch_f1 if intent is not None else None
    f2 = intent.switch_f2 if intent is not None else None
    return {
        "A": _read_one_switch("A", f1, factory),
        "B": _read_one_switch("B", f2, factory),
    }


def replication_tab(replication: ReplicationIntent) -> dict[str, Any]:
    return {
        "peer_host": replication.peer.host,
        "rows": [
            {"vvset": r.vvset, "mode": r.mode, "rpo_minutes": r.rpo_minutes, "peer_cpg": r.peer_cpg}
            for r in replication.protections
        ],
        "failover_test": replication.failover_test,
        "rtt_ms": replication.rtt_ms,
    }


def _collect_peer_network(creds: EndpointCreds, deps: CollectorClients) -> dict[str, str]:
    """Read `shownet` from the secondary array read-only so the RCIP/RCFC System Configuration table
    populates IP, Netmask, Gateway, NTP, and DNS for both arrays."""
    array_cli = deps.array_cli or make_array_cli
    try:
        with array_cli(creds) as cli:
            out = cli.run("shownet")
    except (DeviceError, RuntimeError, ValueError, OSError):
        return {}
    parsed = parse_asbuilt_fields(f"===== $ shownet =====\n{out}")
    return {
        "mgmt_ip": str(parsed.get("mgmt_ip") or ""),
        "netmask": str(parsed.get("netmask") or ""),
        "gateway": str(parsed.get("gateway") or ""),
        "ntp": str(parsed.get("ntp") or ""),
        "dns": str(parsed.get("dns") or ""),
    }


def _collect_intent_views(
    raw: dict[str, Any], creds: EndpointCreds,
    intent: ProvisioningIntent | None, deps: CollectorClients,
) -> None:
    if intent is None:
        return
    raw["iscsi_network_rows"] = [r.model_dump(mode="json") for r in intent.iscsi_network]
    if intent.peer_ports is not None:
        raw["peer_ports_rows"] = [r.model_dump(mode="json") for r in intent.peer_ports.ports]
    if intent.replication is not None:
        raw["replication_tab"] = replication_tab(intent.replication)
        primary_view = deps.read_replication(creds)
        raw["replication_primary"] = primary_view
        raw["replication_peer"] = deps.read_replication(intent.replication.peer)
        raw["replication_peer_network"] = _collect_peer_network(intent.replication.peer, deps)
        names = rc_group_names(SimpleNamespace(
            replication_primary=primary_view,
            replication_result=raw.get("replication_result"),
            replication_plan=raw.get("replication_plan"),
        ))
        if names:
            details, detail_errors = deps.read_replication_details(creds, names)
            raw["replication_details"] = details
            raw["replication_details_errors"] = detail_errors
    if intent.snapshots is not None:
        raw["snapshots_tab"] = [r.model_dump(mode="json") for r in intent.snapshots.requests]
        raw["snapshots_view"] = deps.read_snapshots(creds)


def collect_snapshot(
    coord: Any,
    run: RunRecord,
    creds: EndpointCreds,
    *,
    overrides: OperatorOverrides | None = None,
    clients: CollectorClients | None = None,
) -> AsBuiltSnapshot:
    """Collect every read-only source and validate once into an immutable `AsBuiltSnapshot`."""
    deps = clients or CollectorClients()
    ov = overrides or OperatorOverrides()
    item: ArrayWorkItem = coord.get_work_item(run.run_id)
    raw = collect_array(creds, deps)
    raw["generated_at"] = datetime.now(UTC)
    raw["mode"] = run.mode
    raw["selected_steps"] = list(run.selected_steps)
    raw["run_created_at"] = run.created_at
    raw.update(collect_run_records(coord.list_events(run.run_id), coord.list_commands(run.run_id)))
    intent = coord.store.get_provisioning_intent(run.run_id)
    raw["switches"] = collect_switches(intent, brocade_factory=deps.brocade)
    _collect_intent_views(raw, creds, intent, deps)
    raw["customer"] = ov.customer or item.customer_name or ""
    raw["site"] = ov.site or item.site or ""
    raw["application_workload"] = ov.application_workload or item.application_workload or ""
    raw["purpose"] = ov.purpose or item.storage_purpose or ""
    # ADR 0026: after every device read so a device first reached for this document is listed too.
    raw["trusted_devices"] = [
        DevicePinInfo.of(pin).model_dump(mode="json")
        for pin in coord.device_pins(run.run_id)
    ]
    return AsBuiltSnapshot.model_validate(raw)
