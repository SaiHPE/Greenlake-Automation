"""Array port sections of the as-built document:
- iSCSI network VLAN-tagged addresses and switch handoff (SPEC-024 R7)
- Peer ports for migration (SPEC-025 R9)

Pure state-only document rendering over read-only data in ``AsBuiltSnapshot``; no I/O.
"""

from __future__ import annotations

import ipaddress

from alletra_onboard.application.documents.asbuilt_docx import (
    add_h1,
    add_mono,
    add_para,
    add_table,
    add_table_caption,
    read_failed,
)
from alletra_onboard.application.documents.snapshot import AsBuiltSnapshot
from alletra_onboard.application.provisioning.discovery import parse_iscsi_vlans
from alletra_onboard.application.provisioning.iscsi_network import (
    GATEWAY_WINDOW,
    gateway_window,
    gw_line,
    switch_handoff_for,
)
from alletra_onboard.application.provisioning.peer_ports_read import (
    parse_showport_par,
    parse_showport_peer,
    parse_showport_ports,
)
from alletra_onboard.domain.array_parse import parse_showport_roles
from alletra_onboard.domain.network import IscsiVlanAction, IscsiVlanInterface, IscsiVlanRequest

# ------------------------------------------------------------------ SPEC-024 R7: iSCSI network


def _prefix(mask: str) -> str:
    try:
        return str(ipaddress.ip_network(f"0.0.0.0/{mask}").prefixlen)
    except ValueError:
        return mask


def _read_iscsi_vlans(raw_answer: str) -> tuple[list[IscsiVlanInterface], str]:
    answer = raw_answer.strip()
    if answer.lower().startswith("error"):
        return [], answer.splitlines()[0]
    try:
        return parse_iscsi_vlans(answer), ""
    except ValueError as exc:
        return [], str(exc)


def _add_pending_iscsi_gateways(doc, rows: list[dict], vlans: list[IscsiVlanInterface]) -> None:
    gateways: dict[tuple[object, object], str] = {(v.nsp, v.vlan_id): v.gateway for v in vlans}
    pending = []
    for row in rows:
        key = (row.get("nsp"), row.get("vlan_id"))
        if row.get("gateway") and key in gateways and not gateways[key]:
            req = IscsiVlanRequest.model_validate(row)
            pending.append(IscsiVlanAction(nsp=req.nsp, vlan_id=req.vlan_id, state="exists", gateway_cli=gw_line(req)))
    if not pending:
        return
    add_para(doc, "Gateways scheduled for a change window", bold=True)
    add_para(
        doc,
        "A gateway is planned for "
        + ", ".join(f"{a.nsp} VLAN {a.vlan_id}" for a in pending)
        + f", and is not yet configured on the array. {GATEWAY_WINDOW}",
    )
    add_mono(doc, gateway_window(pending))


def _add_iscsi_vlan_table(doc, name: str, data: AsBuiltSnapshot, vlans: list[IscsiVlanInterface]) -> None:
    if not vlans:
        add_para(doc, f"{name} has no VLAN-tagged iSCSI addresses configured.")
        return
    roles, _wwn = parse_showport_roles(data.showport)
    add_para(
        doc,
        f"Configured VLAN-tagged iSCSI interfaces on {name} (showport -iscsivlans). Untagged port "
        "addresses remain unchanged and are not repeated here.",
    )
    add_table_caption(doc, f"{name} VLAN-tagged iSCSI interfaces")
    add_table(
        doc,
        ["Port", "VLAN", "Address", "Gateway", "MTU", "Port state"],
        [
            [
                v.nsp,
                str(v.vlan_id),
                f"{v.ip}/{_prefix(v.netmask)}",
                v.gateway or "—",
                v.mtu or "—",
                roles[v.nsp].state if v.nsp in roles else "—",
            ]
            for v in vlans
        ],
    )


def add_iscsi_network_section(doc, data: AsBuiltSnapshot, warnings: list[str]) -> None:
    """SPEC-024 R7: live VLAN-tagged iSCSI interfaces and switch trunk requirements."""
    command = "showport -iscsivlans"
    rows = data.iscsi_network_rows
    vlans, unreadable = _read_iscsi_vlans(data.showport_iscsivlans)
    if not vlans and not rows and not unreadable and command not in data.read_errors:
        return
    add_h1(doc, "iSCSI network")
    if read_failed(doc, data.read_errors, command, warnings):
        return
    if unreadable:
        add_para(doc, f"`{command}` could not be read: {unreadable}")
        warnings.append(f"`{command}` could not be read ({unreadable}); the iSCSI network section is empty.")
        return
    name = data.name or data.serial_no or "the array"
    _add_iscsi_vlan_table(doc, name, data, vlans)
    there = {(v.nsp, v.vlan_id) for v in vlans}
    absent = [r for r in rows if (r.get("nsp"), r.get("vlan_id")) not in there]
    if absent:
        add_para(
            doc,
            "Planned but not currently present on the array: "
            + ", ".join(f"{r.get('nsp')} VLAN {r.get('vlan_id')} ({r.get('ip')})" for r in absent) + ".",
        )
    _add_pending_iscsi_gateways(doc, rows, vlans)
    sentences = switch_handoff_for(name, vlans)
    if sentences:
        add_para(doc, "Network switch VLAN configuration", bold=True)
        add_para(
            doc,
            "Each Ethernet switch port cabled to these array ports must carry the VLANs tagged "
            "and retain its native VLAN for the untagged address:",
        )
        add_mono(doc, sentences)


# ------------------------------------------------------------------ SPEC-025 R9: Peer ports


def _peer_port_rows(data: AsBuiltSnapshot) -> list[list[str]]:
    ports = parse_showport_ports(data.showport)
    params = parse_showport_par(data.showport_par)
    rows: list[list[str]] = []
    for req in data.peer_ports_rows:
        nsp = req.get("nsp", "")
        p, par = ports.get(nsp), params.get(nsp)
        rows.append([
            nsp, p.type if p else "not on the array", f"{par.connmode}, {par.conntype}" if par else "—",
            p.state if p else "—", p.node_wwn if p and p.node_wwn else "—", p.port_wwn if p and p.port_wwn else "—",
            ", ".join(req.get("source_wwpns") or []) or "—",
        ])
    return rows


def add_peer_ports_section(doc, data: AsBuiltSnapshot, _warnings: list[str]) -> None:
    """SPEC-025 R9: live Fibre Channel peer ports configured for data migration."""
    listed = parse_showport_peer(data.showport_peer)
    if not data.peer_ports_rows and not listed:
        return
    add_h1(doc, "Peer ports")
    name = data.name or data.serial_no or "the array"
    add_para(
        doc,
        f"Fibre Channel peer ports on {name} as read from the array. A peer port logs in to the "
        "SAN fabric as an initiator for source-array connectivity.",
    )
    if data.peer_ports_rows:
        add_table_caption(doc, f"{name} configured peer ports")
        add_table(
            doc,
            ["Port", "Type", "Connection", "State", "Node WWN", "Port WWN", "Source ports"],
            _peer_port_rows(data),
        )
    if listed:
        add_table_caption(doc, f"{name} peer port status (showport -peer)")
        add_table(
            doc,
            ["Port", "Mode", "State", "Node WWN", "Port WWN"],
            [[r.nsp, r.mode, r.state, r.node_wwn or "—", r.port_wwn or "—"] for r in listed],
        )
