"""SAN fabric chapter: cabling guidelines, per-fabric switch tables and port maps (SPEC-032 R8)."""

from __future__ import annotations

from dataclasses import dataclass

from alletra_onboard.application.documents.asbuilt_docx import (
    add_bullet,
    add_h1,
    add_h2,
    add_para,
    add_table_caption,
    hpe_table,
)
from alletra_onboard.application.documents.chapters.base import Chapter
from alletra_onboard.application.documents.snapshot import AsBuiltSnapshot, SwitchRead
from alletra_onboard.domain.asbuilt import CH_FABRIC
from alletra_onboard.domain.fabric_parse import (
    FabricShowInfo,
    SwitchPort,
    join_switch_ports,
    parse_chassisshow,
    parse_fabricshow,
    parse_firmwareshow,
    parse_nameserver,
    parse_nscam_ports,
    parse_switchshow,
)
from alletra_onboard.domain.shared import normalize_wwpn, wwpn_colons

FABRIC_GUIDELINES_TEXT = (
    "This section describes the HPE GreenLake for Block storage Fabric Cabling. HFC Ports will be "
    "connected to Redundant Dual SAN Fabrics. The objectives are to achieve load balancing by even "
    "distribution and redundancy by avoiding single point of failure from SAN, Controller Nodes "
    "and Storage Ports."
)
FABRIC_BULLETS = (
    "Each controller node will be connected to both fabrics.",
    "Ports of the same pair of nodes with the same ID should be connected to the same fabric.",
)
SWITCH_TABLE_HEADERS = ["Field", "Value"]
PORT_MAP_HEADERS = ["Port", "Speed", "State", "Connected WWPN", "Identified as"]


@dataclass(frozen=True)
class SwitchSummaryRow:
    fabric: str
    switch_name: str
    domain_id: str
    switch_wwn: str
    ip_address: str
    model: str
    serial_number: str
    fos_version: str
    effective_cfg: str


@dataclass(frozen=True)
class FabricPortRow:
    port: str
    speed: str
    state: str
    connected_wwpn: str
    identified_as: str


@dataclass(frozen=True)
class FabricBlock:
    label: str
    not_collected_reason: str
    switch: SwitchSummaryRow | None
    port_map: tuple[FabricPortRow, ...]
    array_ports_seen: tuple[str, ...]


@dataclass(frozen=True)
class FabricView:
    array_ports_sentence: str
    fabrics: tuple[FabricBlock, ...]


def _join_list_english(items: list[str]) -> str:
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " and " + items[-1]


def _array_fc_wwpn_map(snapshot: AsBuiltSnapshot) -> dict[str, str]:
    """Normalized array FC port WWPN -> n:s:p label (from discovery if present)."""
    out: dict[str, str] = {}
    if snapshot.discovery is not None:
        for port in snapshot.discovery.array_ports:
            if port.protocol == "fc" and port.wwpn:
                out[normalize_wwpn(port.wwpn)] = port.label
    return out


def _run_host_names_by_wwpn(snapshot: AsBuiltSnapshot) -> dict[str, str]:
    """Normalized WWPN -> host name for discovery hosts with ``in_run=True`` only (SPEC-032 R8)."""
    names: dict[str, str] = {}
    if snapshot.discovery is not None:
        for host in snapshot.discovery.hosts:
            if not host.in_run:
                continue
            label = host.name or host.array_host_name
            for w in host.wwpns:
                names[normalize_wwpn(w)] = label
    return names


def _resolve_switch_ip(
    domain_id: int | None, fab: FabricShowInfo, fallback_host: str,
) -> str:
    if domain_id is not None:
        entry = fab.by_domain.get(domain_id)
        if entry is not None and entry.enet_ip:
            return entry.enet_ip
    return fallback_host


def _identify_device(
    ns_dev,
    array_wwpns: dict[str, str],
    host_names: dict[str, str],
    array_serial: str,
) -> tuple[str, str, str] | None:
    """Return (connected_wwpn, identified_as, array_nsp_if_array) or None if out of scope."""
    if ns_dev is None or ns_dev.is_npiv_shadow:
        return None
    wwpn = normalize_wwpn(ns_dev.wwpn)
    disp = wwpn_colons(wwpn)
    is_our_array = (
        wwpn in array_wwpns
        or (bool(ns_dev.array_serial) and (not array_serial or ns_dev.array_serial.upper() == array_serial.upper()))
    )
    if is_our_array:
        nsp = ns_dev.array_nsp or array_wwpns.get(wwpn, "")
        serial = ns_dev.array_serial or array_serial or "Array"
        ident = f"{serial} port {nsp}".strip() if nsp else serial
        return disp, ident, nsp
    if wwpn in host_names:
        return disp, host_names[wwpn], ""
    return None


def _identify_port(
    row: SwitchPort,
    ns_dev,
    array_wwpns: dict[str, str],
    host_names: dict[str, str],
    array_serial: str,
) -> tuple[str, str, str] | None:
    """Return (connected_wwpn, identified_as, array_nsp_if_array) or None if row is out of scope."""
    if row.port_type == "E-Port" and row.state.lower() == "online":
        remote_wwn = wwpn_colons(row.remote_wwn) if row.remote_wwn else ""
        remote = f"{row.remote_name} ({remote_wwn})" if row.remote_name else remote_wwn
        return remote_wwn, remote, ""
    return _identify_device(ns_dev, array_wwpns, host_names, array_serial)


def _append_remote_ports(
    sr: SwitchRead,
    fab: FabricShowInfo,
    scope: tuple[dict[str, str], dict[str, str], str],
    seen_wwpns: set[str],
    rows: list[FabricPortRow],
) -> list[str]:
    """Append array and run-host logins found on remote switches of the fabric (`nscamshow`)."""
    array_wwpns, host_names, array_serial = scope
    remote_nsps: list[str] = []
    for entry in parse_nscam_ports(sr.outputs.get("nscamshow", ""), fab):
        norm = normalize_wwpn(entry.device.wwpn)
        if norm in seen_wwpns:
            continue
        matched = _identify_device(entry.device, array_wwpns, host_names, array_serial)
        if matched is None:
            continue
        conn_wwpn, ident, nsp = matched
        seen_wwpns.add(norm)
        port_label = f"{entry.switch_name} port {entry.port}" if entry.port else entry.switch_name
        rows.append(FabricPortRow(
            port=port_label,
            speed=entry.speed,
            state="Online",
            connected_wwpn=conn_wwpn,
            identified_as=ident,
        ))
        if nsp and nsp not in remote_nsps:
            remote_nsps.append(nsp)
    return remote_nsps


def _build_fabric_block(
    label: str,
    sr: SwitchRead | None,
    array_wwpns: dict[str, str],
    host_names: dict[str, str],
    array_serial: str,
) -> FabricBlock:
    if sr is None:
        return FabricBlock(label, "No switch credentials in this run.", None, (), ())
    if sr.read_error:
        return FabricBlock(label, sr.read_error, None, (), ())
    sw = parse_switchshow(sr.outputs.get("switchshow", ""))
    ch = parse_chassisshow(sr.outputs.get("chassisshow", ""))
    fw = parse_firmwareshow(sr.outputs.get("firmwareshow", ""))
    fab = parse_fabricshow(sr.outputs.get("fabricshow", ""))
    ns = parse_nameserver(sr.outputs.get("nsshow", ""))
    summary = SwitchSummaryRow(
        fabric=f"Fabric {label}",
        switch_name=sw.name,
        domain_id=str(sw.domain) if sw.domain is not None else "",
        switch_wwn=wwpn_colons(sw.wwn) if sw.wwn else "",
        ip_address=_resolve_switch_ip(sw.domain, fab, sr.host),
        model=f"Switch type {sw.switch_type}" if sw.switch_type else "",
        serial_number=ch.serial_num,
        fos_version=fw,
        effective_cfg=sw.effective_cfg,
    )
    rows: list[FabricPortRow] = []
    seen_nsps: list[str] = []
    seen_wwpns: set[str] = set()
    for entry in join_switch_ports(sw, ns):
        matched = _identify_port(entry.port, entry.device, array_wwpns, host_names, array_serial)
        if matched is None:
            continue
        conn_wwpn, ident, nsp = matched
        if entry.device is not None:
            seen_wwpns.add(normalize_wwpn(entry.device.wwpn))
        rows.append(FabricPortRow(
            port=str(entry.port.port),
            speed=entry.port.speed,
            state=entry.port.state,
            connected_wwpn=conn_wwpn,
            identified_as=ident,
        ))
        if nsp and nsp not in seen_nsps:
            seen_nsps.append(nsp)
    for nsp in _append_remote_ports(sr, fab, (array_wwpns, host_names, array_serial), seen_wwpns, rows):
        if nsp not in seen_nsps:
            seen_nsps.append(nsp)
    return FabricBlock(label, "", summary, tuple(rows), tuple(sorted(seen_nsps)))


def _discovery_ports_for_fabric(snapshot: AsBuiltSnapshot, label: str) -> list[str]:
    if snapshot.discovery is None:
        return []
    fab_key = "odd" if label == "A" else "even"
    return sorted({
        p.label for p in snapshot.discovery.array_ports
        if p.protocol == "fc" and p.fabric == fab_key and p.label
    })


def _array_ports_sentence(snapshot: AsBuiltSnapshot, blocks: list[FabricBlock]) -> str:
    clauses: list[str] = []
    for block in blocks:
        if not block.not_collected_reason:
            if block.array_ports_seen:
                clauses.append(f"{_join_list_english(list(block.array_ports_seen))} on Fabric {block.label}")
        else:
            fallback = _discovery_ports_for_fabric(snapshot, block.label)
            if fallback:
                clauses.append(
                    f"{_join_list_english(fallback)} on Fabric {block.label} (from discovery; switch not read)"
                )
    if not clauses:
        return ""
    return "Array FC ports connected: " + "; ".join(clauses) + "."


def build_fabric_view(snapshot: AsBuiltSnapshot) -> FabricView:
    """Pure builder: snapshot -> typed, frozen FabricView (SPEC-032 R8)."""
    array_wwpns = _array_fc_wwpn_map(snapshot)
    host_names = _run_host_names_by_wwpn(snapshot)
    blocks = [
        _build_fabric_block(lbl, snapshot.switches.get(lbl), array_wwpns, host_names, snapshot.serial_no)
        for lbl in ("A", "B")
    ]
    return FabricView(
        array_ports_sentence=_array_ports_sentence(snapshot, blocks),
        fabrics=tuple(blocks),
    )


def render_fabric(doc, snapshot: AsBuiltSnapshot, warnings: list[str]) -> None:
    view = build_fabric_view(snapshot)
    add_h1(doc, "SAN fabric")
    add_para(doc, FABRIC_GUIDELINES_TEXT)
    for bullet in FABRIC_BULLETS:
        add_bullet(doc, bullet)
    if view.array_ports_sentence:
        add_para(doc, view.array_ports_sentence)

    for idx, block in enumerate(view.fabrics):
        h2 = add_h2(doc, f"Fabric {block.label}")
        if idx > 0:
            h2.paragraph_format.page_break_before = True
        if block.not_collected_reason:
            add_para(doc, f"Not collected in this run. {block.not_collected_reason}")
            warnings.append(f"Fabric {block.label} switch was not collected: {block.not_collected_reason}")
            continue
        if block.switch is not None:
            s = block.switch
            add_table_caption(doc, f"Fabric {block.label} switch details")
            hpe_table(
                doc,
                SWITCH_TABLE_HEADERS,
                [
                    ["Fabric", s.fabric],
                    ["Switch name", s.switch_name],
                    ["Domain ID", s.domain_id],
                    ["Switch WWN", s.switch_wwn],
                    ["IP address", s.ip_address],
                    ["Model", s.model],
                    ["Serial number", s.serial_number],
                    ["FOS version", s.fos_version],
                    ["Effective configuration", s.effective_cfg],
                ],
                widths=[0.30, 0.70],
                font_size=7,
                header_size=7,
            )
        add_table_caption(doc, f"Fabric {block.label} port map")
        port_rows = [
            [r.port, r.speed, r.state, r.connected_wwpn, r.identified_as]
            for r in block.port_map
        ]
        hpe_table(doc, PORT_MAP_HEADERS, port_rows, font_size=7, header_size=7)
        if not port_rows:
            add_para(doc, f"No array, run-host, or E-port logins found on Fabric {block.label}.")


FABRIC_CHAPTER = Chapter(
    key=CH_FABRIC,
    title="SAN fabric",
    render=render_fabric,
)
