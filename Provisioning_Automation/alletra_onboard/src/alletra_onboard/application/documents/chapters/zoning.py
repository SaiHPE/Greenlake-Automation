"""SAN zoning chapter: brief, rules, naming reference, host logins, and observations (SPEC-032 R9)."""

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
from alletra_onboard.application.documents.snapshot import AsBuiltSnapshot
from alletra_onboard.application.provisioning.discovery import UNCLAIMED_HOST, parse_showhost
from alletra_onboard.domain.asbuilt import CH_ZONING
from alletra_onboard.domain.fabric_parse import parse_fabric_nameserver
from alletra_onboard.domain.shared import normalize_wwpn, wwpn_colons
from alletra_onboard.domain.workflow import enabled_steps
from alletra_onboard.domain.zoning import proposed_array_alias, proposed_host_alias

ZONING_BRIEF_P1 = (
    "HPE Recommended zoning one initiator to multiple targets per zone (zoning by HBA) where one "
    "server port is zoned to one or more array ports of a storage as needed. Zoning will be "
    "implemented factoring the resiliency, performance, and redundancy to avoid single point of "
    "failure."
)
ZONING_BRIEF_P2 = (
    "This offers a balance between zone management and protection from disruptions in fabric. "
    "Single initiator zoning mode will be followed."
)
ZONING_RULES = (
    "Zone by WWPN.",
    "Each host needs at least two paths from the two nodes of the same node pair (for example 0:3:1 and 1:3:2).",
    "No more than 128 initiators per array front-end port.",
    "Normal hosts use two paths; hypervisor hosts use at most four paths.",
    "Peer Persistence hosts are zoned to both arrays.",
)
ZONING_TABLE_HEADERS = ["Server", "HBA", "WWPN", "Fabric", "Alletra ports seen"]


@dataclass(frozen=True)
class FabricArrayPorts:
    label: str
    ports: tuple[str, ...]
    from_discovery: bool = False


@dataclass(frozen=True)
class ZoningHostRow:
    server: str
    hba: str
    wwpn: str
    fabric: str
    ports_seen: tuple[str, ...]


@dataclass(frozen=True)
class ZoningView:
    array_alias_example: str
    host_alias_example: str
    zone_example: str
    array_ports_by_fabric: tuple[FabricArrayPorts, ...]
    host_rows: tuple[ZoningHostRow, ...]
    observations: tuple[str, ...]
    showhost_not_collected_reason: str = ""
    discovery_missing: bool = False


def _switch_was_read(snapshot: AsBuiltSnapshot, label: str) -> bool:
    sr = snapshot.switches.get(label)
    return sr is not None and not sr.read_error


def _wwpn_fabrics_from_switches(snapshot: AsBuiltSnapshot) -> dict[str, list[str]]:
    fabrics: dict[str, list[str]] = {}
    for label in ("A", "B"):
        if not _switch_was_read(snapshot, label):
            continue
        sr = snapshot.switches[label]
        ns = parse_fabric_nameserver(sr.outputs.get("nsshow", ""), sr.outputs.get("nscamshow", ""))
        for dev in ns.values():
            if dev.is_npiv_shadow:
                continue
            w = normalize_wwpn(dev.wwpn)
            fabrics.setdefault(w, [])
            if label not in fabrics[w]:
                fabrics[w].append(label)
    return fabrics


def _hba_models_by_wwpn(snapshot: AsBuiltSnapshot) -> dict[str, str]:
    models: dict[str, str] = {}
    if snapshot.discovery is not None:
        for hba in snapshot.discovery.host_hbas:
            if hba.model:
                models[normalize_wwpn(hba.wwpn)] = hba.model
    return models


def _run_host_wwpns(snapshot: AsBuiltSnapshot) -> dict[str, str]:
    out: dict[str, str] = {}
    if snapshot.discovery is not None:
        for host in snapshot.discovery.hosts:
            if host.in_run:
                for w in host.wwpns:
                    out[normalize_wwpn(w)] = host.name
    return out


def _switch_array_ports(snapshot: AsBuiltSnapshot, label: str) -> list[str]:
    if not _switch_was_read(snapshot, label):
        return []
    sr = snapshot.switches[label]
    serial = snapshot.serial_no.upper()
    ports: list[str] = []
    ns = parse_fabric_nameserver(sr.outputs.get("nsshow", ""), sr.outputs.get("nscamshow", ""))
    for dev in ns.values():
        if dev.is_npiv_shadow or not dev.array_nsp:
            continue
        if serial and dev.array_serial and dev.array_serial.upper() != serial:
            continue
        if dev.array_nsp not in ports:
            ports.append(dev.array_nsp)
    return sorted(ports)


def _discovery_array_ports(snapshot: AsBuiltSnapshot, label: str) -> list[str]:
    if snapshot.discovery is None:
        return []
    fab_key = "odd" if label == "A" else "even"
    return sorted({
        p.label for p in snapshot.discovery.array_ports
        if p.protocol == "fc" and p.fabric == fab_key and p.label
    })


def _array_ports_by_fabric(snapshot: AsBuiltSnapshot) -> tuple[FabricArrayPorts, ...]:
    result: list[FabricArrayPorts] = []
    for label in ("A", "B"):
        if _switch_was_read(snapshot, label):
            ports = _switch_array_ports(snapshot, label)
            if ports:
                result.append(FabricArrayPorts(label=label, ports=tuple(ports), from_discovery=False))
        else:
            fallback = _discovery_array_ports(snapshot, label)
            if fallback:
                result.append(FabricArrayPorts(label=label, ports=tuple(fallback), from_discovery=True))
    return tuple(result)


def _array_port_to_fabric_from_switches(snapshot: AsBuiltSnapshot) -> dict[str, str]:
    """Map array n:s:p -> fabric label strictly from read switches (H2)."""
    mapping: dict[str, str] = {}
    for label in ("A", "B"):
        for nsp in _switch_array_ports(snapshot, label):
            mapping[nsp] = label
    return mapping


def _resolve_wwpn_fabric(
    norm_wwpn: str,
    ports_seen: list[str],
    port_fabrics: dict[str, str],
    ns_fabrics: dict[str, list[str]],
) -> str:
    """Resolve fabric from the array ports seen (via switch port maps), falling back to local nsshow."""
    seen_fabs = [fab for fab in ("A", "B") if any(port_fabrics.get(p) == fab for p in ports_seen)]
    if seen_fabs:
        return ", ".join(seen_fabs)
    return ", ".join(ns_fabrics.get(norm_wwpn, []))


def _build_host_rows(
    snapshot: AsBuiltSnapshot,
    port_fabrics: dict[str, str],
    ns_fabrics: dict[str, list[str]],
    hba_models: dict[str, str],
    run_wwpns: dict[str, str],
) -> list[ZoningHostRow]:
    rows: list[ZoningHostRow] = []
    for ah in parse_showhost(snapshot.showhost_d):
        is_claimed = ah.name != UNCLAIMED_HOST
        for wwpn, ports in ah.wwpns.items():
            norm = normalize_wwpn(wwpn)
            server = ah.name if is_claimed else run_wwpns.get(norm, "")
            if not server:
                continue  # unknown unclaimed login excluded (SPEC-032 R9)
            rows.append(ZoningHostRow(
                server=server,
                hba=hba_models.get(norm, ""),
                wwpn=wwpn_colons(norm),
                fabric=_resolve_wwpn_fabric(norm, ports, port_fabrics, ns_fabrics),
                ports_seen=tuple(ports),
            ))
    return rows


def _missing_login_observations(snapshot: AsBuiltSnapshot, logged_wwpns: set[str]) -> list[str]:
    if snapshot.discovery is None:
        return []
    return [
        f"{host.name} has no FC login on the array."
        for host in snapshot.discovery.hosts
        if host.in_run and host.wwpns
        and not any(normalize_wwpn(w) in logged_wwpns for w in host.wwpns)
    ]


def _single_fabric_observations(snapshot: AsBuiltSnapshot, rows: list[ZoningHostRow]) -> list[str]:
    if not (_switch_was_read(snapshot, "A") and _switch_was_read(snapshot, "B")):
        return []
    fabrics_per_host: dict[str, set[str]] = {}
    for row in rows:
        if not row.ports_seen:
            continue
        for f in (x.strip() for x in row.fabric.split(",") if x.strip()):
            fabrics_per_host.setdefault(row.server, set()).add(f)
    return [
        f"{host} logs in to the array on Fabric {next(iter(fabs))} only."
        for host, fabs in fabrics_per_host.items()
        if len(fabs) == 1
    ]


def _build_observations(snapshot: AsBuiltSnapshot, rows: list[ZoningHostRow]) -> list[str]:
    obs: list[str] = []
    logged_wwpns: set[str] = set()
    for row in rows:
        if row.ports_seen:
            logged_wwpns.add(normalize_wwpn(row.wwpn))
            nodes = {p.split(":")[0] for p in row.ports_seen if ":" in p}
            if len(nodes) == 1:
                only_node = next(iter(nodes))
                obs.append(
                    f"{row.server} ({row.wwpn}) sees ports on node {only_node} only "
                    f"({', '.join(row.ports_seen)})."
                )
    obs.extend(_single_fabric_observations(snapshot, rows))
    obs.extend(_missing_login_observations(snapshot, logged_wwpns))
    return obs


def _same_fabric_example(
    snapshot: AsBuiltSnapshot,
    ports_by_fab: tuple[FabricArrayPorts, ...],
    rows: list[ZoningHostRow],
) -> tuple[str, str, str]:
    """Pick a real host WWPN and array port on the same fabric; empty strings if none exist (L1)."""
    fab_ports = {entry.label: entry.ports[0] for entry in ports_by_fab if entry.ports}
    ordered = [r for r in rows if r.ports_seen] + [r for r in rows if not r.ports_seen]
    for row in ordered:
        row_fabs = [x.strip() for x in row.fabric.split(",") if x.strip()]
        for fab in row_fabs:
            nsp = fab_ports.get(fab)
            if nsp:
                arr_alias = proposed_array_alias(nsp, snapshot.wwn or "", snapshot.serial_no)
                host_alias = proposed_host_alias(row.server, normalize_wwpn(row.wwpn), 1)
                return arr_alias, host_alias, f"{host_alias}_{arr_alias}"
    return "", "", ""


def _showhost_absent_reason(snapshot: AsBuiltSnapshot) -> str:
    err = snapshot.read_errors.get("showhost -d")
    if err:
        return err
    if not snapshot.showhost_d.strip():
        return "showhost -d was not collected in this run."
    return ""


def build_zoning_view(snapshot: AsBuiltSnapshot) -> ZoningView:
    """Pure builder: snapshot -> typed, frozen ZoningView (SPEC-032 R9)."""
    ports_by_fab = _array_ports_by_fabric(snapshot)
    disc_missing = snapshot.discovery is None and "discover" in {
        s.key for s in enabled_steps(snapshot.mode, snapshot.selected_steps)
    }
    showhost_reason = _showhost_absent_reason(snapshot)
    if showhost_reason:
        return ZoningView(
            array_alias_example="",
            host_alias_example="",
            zone_example="",
            array_ports_by_fabric=ports_by_fab,
            host_rows=(),
            observations=(),
            showhost_not_collected_reason=showhost_reason,
            discovery_missing=disc_missing,
        )

    port_fabrics = _array_port_to_fabric_from_switches(snapshot)
    ns_fabrics = _wwpn_fabrics_from_switches(snapshot)
    hba_models = _hba_models_by_wwpn(snapshot)
    run_wwpns = _run_host_wwpns(snapshot)
    rows = _build_host_rows(snapshot, port_fabrics, ns_fabrics, hba_models, run_wwpns)
    arr_ex, host_ex, zone_ex = _same_fabric_example(snapshot, ports_by_fab, rows)

    return ZoningView(
        array_alias_example=arr_ex,
        host_alias_example=host_ex,
        zone_example=zone_ex,
        array_ports_by_fabric=ports_by_fab,
        host_rows=tuple(rows),
        observations=tuple(_build_observations(snapshot, rows)),
        showhost_not_collected_reason="",
        discovery_missing=disc_missing,
    )


def _naming_reference_text(view: ZoningView) -> str:
    if view.array_alias_example and view.host_alias_example:
        return (
            f"Array port alias: array serial, then N node S slot P port, for example {view.array_alias_example}. "
            f"Host HBA alias: host name, then hba and HBA number, for example {view.host_alias_example}. "
            f"Zone: host alias, underscore, array alias, for example {view.zone_example}."
        )
    return (
        "Array port alias: array serial, then N node S slot P port. "
        "Host HBA alias: host name, then hba and HBA number. "
        "Zone: host alias, underscore, array alias."
    )


def render_zoning(doc, snapshot: AsBuiltSnapshot, warnings: list[str]) -> None:
    view = build_zoning_view(snapshot)
    add_h1(doc, "SAN zoning")
    add_para(doc, ZONING_BRIEF_P1)
    add_para(doc, ZONING_BRIEF_P2)
    for rule in ZONING_RULES:
        add_bullet(doc, rule)

    add_h2(doc, "Naming reference")
    add_para(doc, _naming_reference_text(view))
    for entry in view.array_ports_by_fabric:
        suffix = " (from discovery; switch not read)" if entry.from_discovery else ""
        add_para(doc, f"Fabric {entry.label} array ports{suffix}: {', '.join(entry.ports)}.")

    add_h2(doc, "Hosts and array ports seen")
    if view.showhost_not_collected_reason:
        add_para(doc, f"Not collected in this run. {view.showhost_not_collected_reason}")
        warnings.append(
            f"Hosts and array ports seen were not collected: {view.showhost_not_collected_reason}"
        )
    else:
        add_table_caption(doc, "Hosts and array ports seen")
        table_rows = [
            [r.server, r.hba, r.wwpn, r.fabric, ", ".join(r.ports_seen)]
            for r in view.host_rows
        ]
        hpe_table(
            doc, ZONING_TABLE_HEADERS, table_rows,
            widths=[0.22, 0.18, 0.24, 0.10, 0.26], font_size=7, header_size=7,
        )
        if not table_rows:
            add_para(doc, "No Fibre Channel host logins found on the array.")
        if view.discovery_missing:
            add_para(
                doc,
                "Not collected in this run. Discovery was not run, so HBA models are blank and "
                "unclaimed logins cannot be attributed to hosts.",
            )
            warnings.append(
                "Discovery was not run; HBA models are blank and unclaimed logins cannot be attributed."
            )

    if view.observations:
        add_h2(doc, "Observations")
        for note in view.observations:
            add_bullet(doc, note)


ZONING_CHAPTER = Chapter(
    key=CH_ZONING,
    title="SAN zoning",
    render=render_zoning,
)
