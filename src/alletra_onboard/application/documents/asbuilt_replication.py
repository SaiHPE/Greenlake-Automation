"""Activity 3 — HPE Alletra Storage MP B10000 Replication (RCIP / RCFC) As-Built section.

Renders the structured RCIP/RCFC as-built layout on the base HPE Graphik R4 template:
Acronyms, Introduction/Purpose/Scope/Assumptions/Risks, Hardware Architecture & Remote Copy
software with diagrams, Cabling & Frontend port definitions, live Primary vs Secondary System
Configuration, Partnership & Links, Link Latency, live Remote Copy Groups & Volume details
(`showrcopy` / `showrcopy -d`), Async Periodic design, CLI configuration reference, Operational
Failover/Failback Runbook, and Monitoring & Observability.

All device configuration tables are read live from both arrays; no tool command logs or
removal scripts appear in customer-facing documents.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, NamedTuple

from alletra_onboard.application.documents.asbuilt_docx import (
    add_h1,
    add_h2,
    add_para,
    add_table,
    add_table_caption,
)
from alletra_onboard.application.documents.asbuilt_replication_content import (
    ReplicationContext,
    render_acronyms,
    render_architecture,
    render_async_design,
    render_introduction,
)
from alletra_onboard.application.documents.asbuilt_replication_runbook import (
    render_cli_reference,
    render_monitoring,
    render_operational_runbook,
)
from alletra_onboard.application.documents.snapshot import AsBuiltSnapshot
from alletra_onboard.application.replication.link_check import PING_COUNT
from alletra_onboard.application.replication.plan_check import find_partnership
from alletra_onboard.application.replication.verify import peer_group_name
from alletra_onboard.domain.replication import (
    RTT_LIMIT_MS,
    RcGroup,
    ReplicationArrayView,
    rtt_limit_ms,
    rtt_limit_text,
)


class _RcSide(NamedTuple):
    view: ReplicationArrayView | None
    name: str
    err: str


def _resource_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", ".")) / "alletra_onboard" / "resources"
    return Path(__file__).resolve().parents[2] / "resources"


def _rc_view(view: ReplicationArrayView | None, name_fallback: str) -> _RcSide:
    if view is None:
        return _RcSide(None, name_fallback, "not read")
    err = view.read_error or ""
    return _RcSide(None if err else view, view.name or view.host or name_fallback, err)


def rc_group_names(data: Any) -> list[str]:
    """Return every live Remote Copy group name to inspect with `showrcopy -d`."""
    primary = getattr(data, "replication_primary", None)
    names: list[str] = []
    if primary is not None and not getattr(primary, "read_error", None):
        names.extend(g.name for g in getattr(primary, "groups", []) if g.name)
    for source_name, key in (("replication_result", "outcomes"), ("replication_plan", "actions")):
        payload = getattr(data, source_name, None) or {}
        for item in payload.get(key, []):
            if item.get("kind") == "group" and item.get("name"):
                names.append(item["name"])
    return list(dict.fromkeys(names))


def _cell(value: str) -> str:
    return "—" if value in ("", "NA", "-") else value


def _with_id(name: str, number: int | None) -> str:
    return _cell(name) + (f" ({number})" if number is not None else "")


def _detect_transport(data: AsBuiltSnapshot, a: _RcSide, b: _RcSide) -> str:
    partnership = find_partnership(a.view, b.view) if a.view is not None and b.view is not None else None
    if partnership is not None:
        return partnership.transport
    if a.view is not None and any(t.is_fc for t in a.view.targets):
        return "FC"
    return ((data.replication_report or {}).get("partnership") or {}).get("transport", "IP")


def _rc_port_summary(view: ReplicationArrayView | None, transport: str) -> tuple[str, str]:
    """Return (ports_label, detail_label) for the System Configuration table."""
    if view is None:
        return "—", "—"
    if transport == "FC":
        fc_targets = {t.name for t in view.targets if t.is_fc}
        fc_links = [lk for lk in view.links if lk.target in fc_targets and not lk.inbound]
        ports = " & ".join(dict.fromkeys(lk.nsp for lk in fc_links))
        detail = " | ".join(f"{lk.nsp} → {lk.address}" for lk in fc_links)
        return ports or "—", detail or "—"
    ports = " & ".join(p.nsp for p in view.rcip_ports)
    detail = " | ".join(p.ip for p in view.rcip_ports if p.ip)
    return ports or "—", detail or "—"


def _rc_example_arg(view: ReplicationArrayView | None, transport: str) -> str:
    if view is not None and transport == "IP" and view.rcip_ports:
        pairs = [f"{p.nsp}:{p.ip}" for p in view.rcip_ports if p.ip]
        if pairs:
            return " ".join(pairs[:2])
    if view is not None and transport == "FC":
        fc_targets = {t.name for t in view.targets if t.is_fc}
        links = [f"{lk.nsp}:{lk.address}" for lk in view.links if lk.target in fc_targets and not lk.inbound]
        if links:
            return " ".join(links[:2])
    return "0:4:3:PEER_IP_1 1:4:3:PEER_IP_2" if transport == "IP" else "0:3:1:PEER_WWN_1 1:3:1:PEER_WWN_2"


def _build_context(data: AsBuiltSnapshot, a: _RcSide, b: _RcSide, transport: str) -> ReplicationContext:
    groups = a.view.groups if a.view is not None else []
    modes = {g.mode_key for g in groups}
    if modes == {"sync"}:
        mode_label = "synchronous"
    elif modes == {"sync", "async"}:
        mode_label = "synchronous and asynchronous periodic"
    else:
        mode_label = "asynchronous periodic"
    sample_group = groups[0].name if groups else "RC_GROUP_NAME"
    sample_cpg = next(iter(a.view.cpg_free_mib), "SSD_r6") if a.view and a.view.cpg_free_mib else "SSD_r6"
    return ReplicationContext(
        primary_name=a.name,
        secondary_name=b.name,
        transport=transport,
        mode_label=mode_label,
        primary_rc_example=_rc_example_arg(b.view, transport),
        secondary_rc_example=_rc_example_arg(a.view, transport),
        sample_group=sample_group,
        sample_cpg=sample_cpg,
    )


def _add_system_configuration(doc, data: AsBuiltSnapshot, a: _RcSide, b: _RcSide, transport: str) -> None:
    add_h2(doc, "System configuration")
    add_para(
        doc,
        "Live management and Remote Copy port configuration read from both the primary and secondary storage arrays.",
    )
    p_net = {
        "mgmt_ip": data.mgmt_ip or (a.view.host if a.view else ""),
        "netmask": data.netmask,
        "gateway": data.gateway,
        "ntp": data.ntp,
        "dns": data.dns,
    }
    s_net = dict(data.replication_peer_network or {})
    if not s_net.get("mgmt_ip") and b.view is not None:
        s_net["mgmt_ip"] = b.view.host

    p_rc_status = (
        f"{a.view.rc_status}{', ' + a.view.rc_health if a.view.rc_health else ''}"
        if a.view else ("Could not be read" if a.err else "—")
    )
    s_rc_status = (
        f"{b.view.rc_status}{', ' + b.view.rc_health if b.view.rc_health else ''}"
        if b.view else ("Could not be read" if b.err else "—")
    )
    p_ports, p_detail = _rc_port_summary(a.view, transport)
    s_ports, s_detail = _rc_port_summary(b.view, transport)
    port_label = "RCFC port" if transport == "FC" else "RCIP port"
    detail_label = "RCFC link detail" if transport == "FC" else "RCIP detail"

    rows = [
        ["Hostname", _cell(a.view.name if a.view else data.name or a.name), _cell(b.view.name if b.view else b.name)],
        ["Serial #", _cell(a.view.serial if a.view else data.serial_no), _cell(b.view.serial if b.view else "")],
        ["OS version", _cell(a.view.os_version if a.view else data.os_version), _cell(b.view.os_version if b.view else "")],
        ["Remote Copy status", _cell(p_rc_status), _cell(s_rc_status)],
        ["IP address", _cell(p_net["mgmt_ip"]), _cell(s_net.get("mgmt_ip", ""))],
        ["Netmask", _cell(p_net["netmask"]), _cell(s_net.get("netmask", ""))],
        ["Gateway", _cell(p_net["gateway"]), _cell(s_net.get("gateway", ""))],
        ["NTP", _cell(p_net["ntp"]), _cell(s_net.get("ntp", ""))],
        ["DNS", _cell(p_net["dns"]), _cell(s_net.get("dns", ""))],
        [port_label, p_ports, s_ports],
        [detail_label, p_detail, s_detail],
    ]
    add_table_caption(doc, "HPE Alletra Storage MP B10000 Remote Copy system configuration")
    add_table(doc, ["Parameter", "Primary array", "Secondary array"], rows, widths=[0.26, 0.37, 0.37])


def _add_partnership_and_links(doc, a: _RcSide, b: _RcSide, transport: str) -> None:
    add_h2(doc, "Remote Copy partnership and links")
    partnership = find_partnership(a.view, b.view) if a.view is not None and b.view is not None else None
    if partnership is None or a.view is None or b.view is None:
        reason = " (one or both arrays could not be read)" if (a.err or b.err) else ""
        add_para(
            doc,
            f"No active Remote Copy partnership between {a.name} and {b.name} was confirmed at document "
            f"generation time{reason}.",
        )
        return
    transport_note = "over Fibre Channel (matched by port WWN)" if transport == "FC" else "over RCIP (matched by link address)"
    add_para(
        doc,
        f"Active partnership confirmed {transport_note}: {a.name} → {b.name} via target "
        f"'{partnership.target_on_primary}' ({partnership.links_primary_up}/{partnership.links_primary_total} links Up); "
        f"{b.name} → {a.name} via target '{partnership.target_on_peer}' "
        f"({partnership.links_peer_up}/{partnership.links_peer_total} links Up).",
    )
    link_rows = [
        [side.name, t.name, t.policy or "—", f"{link.nsp} → {link.address}", link.status]
        for side in (a, b) if side.view is not None
        for t in side.view.targets
        for link in side.view.links
        if link.target == t.name and not link.inbound
    ]
    if link_rows:
        col_hdr = "Link (port → peer port WWN)" if transport == "FC" else "Link (port → peer address)"
        add_table_caption(doc, "Remote Copy targets and active replication links")
        add_table(doc, ["Array", "Target", "Policy", col_hdr, "Status"], link_rows, widths=[0.22, 0.22, 0.16, 0.28, 0.12])


def _add_link_latency(doc, data: AsBuiltSnapshot, transport: str) -> None:
    if transport == "FC":
        tab = data.replication_tab or {}
        rtt = tab.get("rtt_ms")
        if rtt is None:
            return
        modes = sorted({r.get("mode") for r in tab.get("rows", []) if r.get("mode")}) or ["async"]
        over = [m for m in modes if rtt > rtt_limit_ms("FC", m)]
        verdict = "within HPE supported limits." if not over else f"above the HPE limit for {'/'.join(over)}."
        limits = "; ".join(rtt_limit_text("FC", m) for m in modes)
        add_h2(doc, "Replication link latency")
        add_para(doc, f"Recorded Fibre Channel round-trip time: {rtt:g} ms ({limits}; {verdict})")
        return

    check = data.link_check or {}
    results = check.get("results", [])
    measured = [r for r in results if r.get("status") == "measured" and r.get("latency_ms") is not None]
    if not measured:
        return
    modes = check.get("modes", [])
    limits = "; ".join(rtt_limit_text("IP", m) for m in modes if m in RTT_LIMIT_MS["IP"])
    worst = max(r["latency_ms"] for r in measured)
    over = [m for m in modes if worst > rtt_limit_ms("IP", m)]
    verdict = "within HPE supported limits." if not over else f"above the HPE limit for {'/'.join(over)}."
    add_h2(doc, "Replication link latency")
    add_para(
        doc,
        f"Measured via checkrclink ({check.get('at', '')}): worst round-trip latency {worst:g} ms across "
        f"{len(measured)} link(s). {limits}. Result is {verdict}",
    )
    rows = []
    by_ping = False
    for r in results:
        pair = r.get("pair", {})
        link = f"Primary {pair.get('nsp_a', '')} ({pair.get('ip_a', '')}) → Secondary {pair.get('nsp_b', '')} ({pair.get('ip_b', '')})"
        if r.get("status") == "measured":
            lost = r.get("pings_lost_pct")
            ping = (r.get("detail") or "").startswith("Measured with ping")
            by_ping = by_ping or ping
            rows.append([link, f"{r.get('latency_ms'):g} ms" + (" (ping)" if ping else ""), f"{lost:g} %" if lost is not None else "—"])
        else:
            rows.append([link, "Not measured", r.get("detail") or "—"])
    add_table_caption(doc, "Measured RCIP link latency")
    add_table(doc, ["Link", "Latency", "Packet loss"], rows, widths=[0.56, 0.20, 0.24])
    if by_ping:
        add_para(doc, f"(ping): measured via {PING_COUNT} ICMP echo requests over the RCIP port.")


def _group_frequency(group: RcGroup, tab: dict[str, Any]) -> str:
    if group.mode_key == "sync":
        return "Synchronous (every write)"
    period = group.period
    rpo = next(
        (r.get("rpo_minutes") for r in tab.get("rows", []) if group.name.startswith(str(r.get("vvset") or ""))),
        None,
    )
    if rpo and period:
        return f"RPO {rpo} min (period {period})"
    return f"Period {period}" if period else "Periodic"


def _add_group_detail(doc, data: AsBuiltSnapshot, group: RcGroup, a_name: str, warnings: list[str]) -> None:
    detail = (data.replication_details or {}).get(group.name)
    if detail is None:
        err = (data.replication_details_errors or {}).get(group.name)
        if err:
            warnings.append(f"Remote Copy group {group.name} details could not be read ({err}).")
        return
    add_para(doc, f"Group detail: {group.name}", bold=True)
    settings = [
        ["Target", _cell(detail.target)],
        ["Mode", _cell(detail.mode)],
        ["Frequency / period", _cell(detail.period) if detail.period else "Synchronous"],
        ["Policies", ", ".join(detail.options) or "—"],
        ["Role on primary", _cell(detail.role)],
        ["Status", _cell(detail.status)],
        ["Primary CPG / Secondary CPG", f"{_cell(detail.local_user_cpg)} / {_cell(detail.remote_user_cpg)}"],
        ["Last sync", _cell(detail.last_sync)],
        ["Volume count", str(len(detail.volumes))],
    ]
    add_table_caption(doc, f"{group.name} configuration ({a_name})")
    add_table(doc, ["Setting", "Value"], settings, widths=[0.35, 0.65])
    if detail.volumes:
        add_table_caption(doc, f"{group.name} replicated volumes")
        add_table(
            doc,
            ["Primary volume (ID)", "Secondary volume (ID)", "Sync status", "Last sync", "Resync snapshot", "Volume set (primary / secondary)"],
            [
                [
                    _with_id(v.local_name, v.local_id),
                    _with_id(v.remote_name, v.remote_id),
                    _cell(v.sync_status),
                    _cell(v.last_sync),
                    _cell(v.resync_snapshot),
                    f"{_cell(v.local_set)} / {_cell(v.remote_set)}",
                ]
                for v in detail.volumes
            ],
            widths=[0.18, 0.18, 0.12, 0.17, 0.17, 0.18],
        )


def _add_replication_details(doc, data: AsBuiltSnapshot, a: _RcSide, b: _RcSide, warnings: list[str]) -> None:
    add_h2(doc, "Replication details")
    groups = a.view.groups if a.view is not None else []
    if a.view is None:
        add_para(doc, f"Remote Copy groups could not be read from {a.name}.")
        return
    if not groups:
        add_para(doc, f"No Remote Copy groups are currently configured on {a.name}.")
        add_table_caption(doc, "Remote Copy groups")
        add_table(
            doc,
            ["Replication group name", "Volume name(s)", "Mode", "Frequency / RPO", "Status"],
            [["", "", "", "", ""]],
            widths=[0.24, 0.28, 0.12, 0.20, 0.16],
        )
        return

    tab = data.replication_tab or {}
    summary_rows: list[list[str]] = []
    vol_rows: list[list[str]] = []
    details = data.replication_details or {}
    for g in groups:
        bg = b.view.group(peer_group_name(g.name, a.view)) if b.view is not None else None
        peer_role = bg.role if bg else ("Could not be read" if b.err else "—")
        synced = sum(1 for v in g.volumes if v.sync_status.lower() == "synced")
        status = f"{g.status} · {synced}/{len(g.volumes)} Synced"
        if g.last_sync and g.last_sync != "NA":
            status += f" · last sync {g.last_sync}"
        vol_names = ", ".join(v.local_name for v in g.volumes) or "—"
        summary_rows.append([
            g.name, vol_names, g.mode or "—", _group_frequency(g, tab),
            ", ".join(g.options) or "—", f"{g.role or '—'} / {peer_role}", status,
        ])
        if g.name not in details:
            for v in g.volumes:
                size = a.view.volume_size_mib.get(v.local_name)
                vol_rows.append([
                    g.name, v.local_name, f"{size / 1024:g}" if size else "—",
                    v.remote_name or "—", v.sync_status or "—",
                    v.last_sync if v.last_sync and v.last_sync != "NA" else "—",
                ])

    add_table_caption(doc, "Configured Remote Copy groups")
    add_table(
        doc,
        ["Replication group", "Volumes", "Mode", "Frequency / RPO", "Policies", "Role (Primary / Secondary)", "Status"],
        summary_rows,
        widths=[0.15, 0.17, 0.08, 0.14, 0.15, 0.13, 0.18],
    )
    if vol_rows:
        add_table_caption(doc, "Replicated volumes")
        add_table(
            doc,
            ["Group", "Primary volume", "Size (GiB)", "Secondary volume", "Sync status", "Last sync"],
            vol_rows,
            widths=[0.18, 0.20, 0.10, 0.20, 0.12, 0.20],
        )
    for g in groups:
        _add_group_detail(doc, data, g, a.name, warnings)


def add_replication_section(doc, data: AsBuiltSnapshot, warnings: list[str]) -> None:
    tab = data.replication_tab or {}
    a = _rc_view(data.replication_primary, data.name or "Primary Array")
    b = _rc_view(data.replication_peer, tab.get("peer_host") or "Secondary Array")
    transport = _detect_transport(data, a, b)
    ctx = _build_context(data, a, b, transport)
    rd = _resource_dir()

    if data.replication_primary is None and data.replication_tab is None:
        warnings.append("Replication live data was not collected; configuration tables are blank.")
    elif a.err:
        warnings.append(f"The replication section could not read the primary array ({a.err}); its states are missing.")
    if data.replication_peer is not None and b.err:
        warnings.append(f"The replication section could not read the peer array ({b.err}); secondary columns are incomplete.")

    render_acronyms(doc)
    render_introduction(doc, ctx)
    render_architecture(doc, ctx, rd)

    add_h1(doc, "Remote Copy configuration")
    if a.err and data.replication_primary is not None:
        add_para(doc, f"Primary array read note ({a.name}): {a.err}")
    if b.err and data.replication_peer is not None:
        add_para(doc, f"Secondary array read note ({b.name}): {b.err}")
    _add_system_configuration(doc, data, a, b, transport)
    _add_partnership_and_links(doc, a, b, transport)
    _add_link_latency(doc, data, transport)
    _add_replication_details(doc, data, a, b, warnings)
    render_async_design(doc, ctx, rd)

    render_cli_reference(doc, ctx)
    render_operational_runbook(doc, ctx)
    render_monitoring(doc)
