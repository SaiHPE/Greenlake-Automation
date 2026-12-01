"""Storage provisioning chapter: fixed-shape tables for array, hosts, volumes, presentations, paths (SPEC-032 R10)."""

from __future__ import annotations

import re
from collections import OrderedDict
from dataclasses import dataclass

from alletra_onboard.application.documents.asbuilt_docx import (
    add_h1,
    add_h2,
    add_para,
    add_table_caption,
    content_widths,
    hpe_table,
    read_failed,
)
from alletra_onboard.application.documents.asbuilt_parse import (
    parse_showvlun_templates_cli,
    parse_showvv,
)
from alletra_onboard.application.documents.chapters.base import Chapter
from alletra_onboard.application.documents.snapshot import AsBuiltSnapshot
from alletra_onboard.application.provisioning.discovery import UNCLAIMED_HOST, parse_showhost
from alletra_onboard.application.provisioning.path_verify import parse_showvlun_active
from alletra_onboard.domain.array_parse import parse_cli_sets, parse_cli_sets_with_ids
from alletra_onboard.domain.asbuilt import CH_PROVISIONING
from alletra_onboard.domain.shared import normalize_wwpn, wwpn_colons
from alletra_onboard.domain.workflow import enabled_steps

_SYSTEM_VOLUME = re.compile(r"^(\.|admin$)")
_COMPR = {"no": "No", "na": "—", "": "—"}

ARRAY_DETAILS_HEADERS = ["Name", "Serial number", "WWNN"]
HOSTS_HEADERS = ["Host ID", "Host name", "Serial number", "Rack", "U location"]
HOST_DETAILS_HEADERS = ["ID", "Host name", "Persona", "HBA WWPN"]
HOST_SETS_HEADERS = ["ID", "Host set name", "Host members"]
VOLUMES_HEADERS = ["Volume", "Provisioning", "Dedup", "Compression", "Size (GiB)", "CPG", "Snapshots", "VV set"]
PRESENTATION_HEADERS = ["LUN ID", "Volume or volume set", "Host or host set", "Size"]
ACTIVE_PATHS_HEADERS = ["LUN", "Volume", "Presented to", "Active paths"]


@dataclass(frozen=True)
class ArrayDetailsRow:
    name: str
    serial_number: str
    wwnn: str


@dataclass(frozen=True)
class HostClusterRow:
    host_id: str
    host_name: str
    serial_number: str
    rack: str
    u_location: str


@dataclass(frozen=True)
class HostDetailRow:
    host_id: str
    host_name: str
    persona: str
    hba_wwpn: str


@dataclass(frozen=True)
class HostSetRow:
    set_id: str
    name: str
    members: tuple[str, ...]


@dataclass(frozen=True)
class VolumeRow:
    name: str
    provisioning: str
    dedup: str
    compression: str
    size_gib: str
    cpg: str
    snapshots: str
    vv_set: str


@dataclass(frozen=True)
class PresentationRow:
    lun_id: str
    volume_or_set: str
    host_or_set: str
    size: str


@dataclass(frozen=True)
class ActivePathRow:
    lun: str
    volume: str
    presented_to: str
    active_paths: str


@dataclass(frozen=True)
class ProvisioningView:
    array_details: ArrayDetailsRow
    hosts: tuple[HostClusterRow, ...]
    host_details: tuple[HostDetailRow, ...]
    host_sets: tuple[HostSetRow, ...]
    volumes: tuple[VolumeRow, ...]
    system_volume_count: int
    snapshot_count: int
    presentations: tuple[PresentationRow, ...]
    active_paths: tuple[ActivePathRow, ...]


def _gib(mib: str) -> str:
    try:
        return f"{int(mib) / 1024:g}"
    except ValueError:
        return ""


def _compression(value: str) -> str:
    return _COMPR.get(value.strip().lower(), f"Yes ({value})")


def _members_of(sets: OrderedDict[str, list[str]]) -> dict[str, list[str]]:
    inverse: dict[str, list[str]] = {}
    for name, members in sets.items():
        for m in members:
            inverse.setdefault(m, []).append(name)
    return inverse


def _discovery_serials(snapshot: AsBuiltSnapshot) -> tuple[dict[str, str], dict[str, str]]:
    """Return (by_initiator_id -> serial, by_name_lower -> serial) from discovery."""
    by_id: dict[str, str] = {}
    by_name: dict[str, str] = {}
    if snapshot.discovery is None:
        return by_id, by_name
    for host in snapshot.discovery.hosts:
        if not host.serial_number:
            continue
        by_name[host.name.lower()] = host.serial_number
        if host.array_host_name:
            by_name[host.array_host_name.lower()] = host.serial_number
        for w in host.wwpns:
            by_id[normalize_wwpn(w)] = host.serial_number
        for iqn in host.iqns:
            by_id[iqn.lower()] = host.serial_number
    return by_id, by_name


def _host_serial(ah, by_id: dict[str, str], by_name: dict[str, str]) -> str:
    for w in ah.wwpns:
        if (s := by_id.get(normalize_wwpn(w))):
            return s
    for iqn in ah.iqns:
        if (s := by_id.get(iqn.lower())):
            return s
    return by_name.get(ah.name.lower(), "")


def _build_volumes(snapshot: AsBuiltSnapshot) -> tuple[list[VolumeRow], dict[str, str], int, int]:
    if snapshot.read_errors.get("showvv"):
        return [], {}, 0, 0
    rows_all = parse_showvv(snapshot.showvv)
    size_key = next((k for k in rows_all[0] if k.startswith("VSize")), "VSize(MiB)") if rows_all else "VSize(MiB)"
    cpg_cmd = next((c for c in snapshot.read_errors if c.startswith("showvv -showcols")), None)
    cpg_by_name: dict[str, str] = {}
    if not cpg_cmd:
        cpg_by_name = {
            r.get("Name", ""): (r.get("CPG") or r.get("UsrCPG") or "") for r in parse_showvv(snapshot.showvv_cpg)
        }
    sets = OrderedDict() if snapshot.read_errors.get("showvvset") else parse_cli_sets(snapshot.showvvset)
    in_sets = _members_of(sets)

    snapshots = [r for r in rows_all if r.get("Type") == "vcopy" or r.get("Prov") == "snp"]
    snap_count: dict[str, int] = {}
    for s in snapshots:
        snap_count[s.get("CopyOf", "")] = snap_count.get(s.get("CopyOf", ""), 0) + 1
    base = [r for r in rows_all if r not in snapshots]
    system = [r for r in base if _SYSTEM_VOLUME.match(r.get("Name", ""))]
    user = [r for r in base if r not in system]

    size_by_vol: dict[str, str] = {}
    vol_rows: list[VolumeRow] = []
    for r in user:
        vname = r.get("Name", "")
        gib = _gib(r.get(size_key, ""))
        if gib:
            size_by_vol[vname] = f"{gib} GiB"
        vol_rows.append(VolumeRow(
            name=vname,
            provisioning=r.get("Prov", "—"),
            dedup=r.get("Dedup", "—"),
            compression=_compression(r.get("Compr", "")),
            size_gib=gib or "—",
            cpg=cpg_by_name.get(vname) or "—",
            snapshots=str(snap_count.get(vname, 0)),
            vv_set=", ".join(in_sets.get(vname, [])) or "—",
        ))
    return vol_rows, size_by_vol, len(system), len(snapshots)


def _build_presentations(
    snapshot: AsBuiltSnapshot, size_by_vol: dict[str, str],
) -> tuple[list[PresentationRow], list[ActivePathRow]]:
    if snapshot.read_errors.get("showvlun -t"):
        return [], []
    templates = parse_showvlun_templates_cli(snapshot.showvlun_t)
    active_ok = not snapshot.read_errors.get("showvlun -a")
    active = parse_showvlun_active(snapshot.showvlun_a) if active_ok else []
    pres_rows: list[PresentationRow] = []
    path_rows: list[ActivePathRow] = []
    for t in templates:
        target = f"host set {t.target[4:]}" if t.target.startswith("set:") else f"host {t.target}"
        pres_rows.append(PresentationRow(
            lun_id=str(t.lun),
            volume_or_set=t.volume,
            host_or_set=target,
            size=size_by_vol.get(t.volume, ""),
        ))
        paths = [p for p in active if p.lun == t.lun and p.volume == t.volume]
        if not active_ok:
            live = "unknown — showvlun -a could not be read"
        elif paths:
            live = f"{len(paths)} on {', '.join(sorted({p.host for p in paths}))}"
        else:
            live = "none — nobody can see this presentation"
        path_rows.append(ActivePathRow(
            lun=str(t.lun), volume=t.volume, presented_to=target, active_paths=live,
        ))
    return pres_rows, path_rows


def build_provisioning_view(snapshot: AsBuiltSnapshot) -> ProvisioningView:
    """Pure builder: snapshot -> typed, frozen ProvisioningView (SPEC-032 R10)."""
    by_id, by_name = _discovery_serials(snapshot)
    host_rows: list[HostClusterRow] = []
    detail_rows: list[HostDetailRow] = []
    if not snapshot.read_errors.get("showhost -d"):
        for ah in parse_showhost(snapshot.showhost_d):
            if ah.name == UNCLAIMED_HOST:
                continue
            host_rows.append(HostClusterRow(
                host_id=ah.host_id,
                host_name=ah.name,
                serial_number=_host_serial(ah, by_id, by_name),
                rack="",
                u_location="",
            ))
            initiators = [wwpn_colons(w) for w in ah.wwpns] + list(ah.iqns)
            if not initiators:
                detail_rows.append(HostDetailRow(ah.host_id, ah.name, ah.persona, ""))
            for init in initiators:
                detail_rows.append(HostDetailRow(ah.host_id, ah.name, ah.persona, init))

    host_sets: list[HostSetRow] = []
    if not snapshot.read_errors.get("showhostset"):
        for sid, sname, members in parse_cli_sets_with_ids(snapshot.showhostset):
            host_sets.append(HostSetRow(set_id=sid, name=sname, members=tuple(members)))

    vol_rows, size_by_vol, sys_cnt, snap_cnt = _build_volumes(snapshot)
    pres_rows, path_rows = _build_presentations(snapshot, size_by_vol)
    return ProvisioningView(
        array_details=ArrayDetailsRow(snapshot.name, snapshot.serial_no, snapshot.wwn),
        hosts=tuple(host_rows),
        host_details=tuple(detail_rows),
        host_sets=tuple(host_sets),
        volumes=tuple(vol_rows),
        system_volume_count=sys_cnt,
        snapshot_count=snap_cnt,
        presentations=tuple(pres_rows),
        active_paths=tuple(path_rows),
    )


def _render_hosts_block(doc, view: ProvisioningView, snapshot: AsBuiltSnapshot, warnings: list[str]) -> None:
    add_h2(doc, "Hosts")
    if not read_failed(doc, snapshot.read_errors, "showhost -d", warnings):
        add_table_caption(doc, "Hosts")
        hpe_table(
            doc, HOSTS_HEADERS,
            [[h.host_id, h.host_name, h.serial_number, h.rack, h.u_location] for h in view.hosts],
            font_size=7, header_size=7,
        )
        if not view.hosts:
            add_para(doc, "The array reports no host objects.")
        if snapshot.discovery is None and "discover" in {
            s.key for s in enabled_steps(snapshot.mode, snapshot.selected_steps)
        }:
            add_para(
                doc,
                "Not collected in this run. Discovery was not run, so host serial numbers are blank.",
            )
            warnings.append("Discovery was not run; host serial numbers in Storage provisioning are blank.")

        add_h2(doc, "Host details")
        add_table_caption(doc, "Host details")
        hpe_table(
            doc, HOST_DETAILS_HEADERS,
            [[d.host_id, d.host_name, d.persona, d.hba_wwpn] for d in view.host_details],
            font_size=7, header_size=7,
        )

    add_h2(doc, "Host sets")
    if not read_failed(doc, snapshot.read_errors, "showhostset", warnings):
        add_table_caption(doc, "Host sets")
        hpe_table(
            doc, HOST_SETS_HEADERS,
            [[s.set_id, s.name, ", ".join(s.members)] for s in view.host_sets],
            widths=[0.10, 0.30, 0.60], font_size=7, header_size=7,
        )
        if not view.host_sets:
            add_para(doc, "No host sets on the array.")


def _render_volumes_block(doc, view: ProvisioningView, snapshot: AsBuiltSnapshot, warnings: list[str]) -> None:
    add_h2(doc, "Volumes")
    if read_failed(doc, snapshot.read_errors, "showvv", warnings):
        return
    cpg_cmd = next((c for c in snapshot.read_errors if c.startswith("showvv -showcols")), None)
    if cpg_cmd:
        warnings.append(f"`{cpg_cmd}` could not be read ({snapshot.read_errors[cpg_cmd]}); the CPG column reads —.")
    add_table_caption(doc, "Volumes")
    rows = [
        [v.name, v.provisioning, v.dedup, v.compression, v.size_gib, v.cpg, v.snapshots, v.vv_set]
        for v in view.volumes
    ]
    hpe_table(
        doc, VOLUMES_HEADERS, rows,
        widths=[0.26, 0.10, 0.08, 0.10, 0.10, 0.12, 0.10, 0.14], font_size=7, header_size=7,
    )
    if not rows:
        add_para(doc, "The array reports no user volumes.")
    add_para(doc, f"Not listed: {view.system_volume_count} system volume(s) and {view.snapshot_count} snapshot(s).")


def _render_presentations_block(doc, view: ProvisioningView, snapshot: AsBuiltSnapshot, warnings: list[str]) -> None:
    add_h2(doc, "Volume presentation")
    if read_failed(doc, snapshot.read_errors, "showvlun -t", warnings):
        return
    add_table_caption(doc, "Volume presentation")
    pres_rows = [[p.lun_id, p.volume_or_set, p.host_or_set, p.size] for p in view.presentations]
    hpe_table(
        doc, PRESENTATION_HEADERS, pres_rows,
        widths=[0.10, 0.38, 0.36, 0.16], font_size=7, header_size=7,
    )
    if not pres_rows:
        add_para(doc, "The array reports no presentations.")

    add_h2(doc, "Active paths")
    read_failed(doc, snapshot.read_errors, "showvlun -a", warnings)
    add_table_caption(doc, "Active paths")
    path_rows = [[p.lun, p.volume, p.presented_to, p.active_paths] for p in view.active_paths]
    hpe_table(
        doc, ACTIVE_PATHS_HEADERS, path_rows,
        widths=[0.08, 0.30, 0.30, 0.32], font_size=7, header_size=7,
    )


def render_provisioning(doc, snapshot: AsBuiltSnapshot, warnings: list[str]) -> None:
    view = build_provisioning_view(snapshot)
    add_h1(doc, "Storage provisioning")

    add_h2(doc, "Array details")
    add_table_caption(doc, "Array details")
    ad = view.array_details
    ad_rows = [[ad.name, ad.serial_number, ad.wwnn]]
    hpe_table(doc, ARRAY_DETAILS_HEADERS, ad_rows, widths=content_widths(ARRAY_DETAILS_HEADERS, ad_rows), font_size=7, header_size=7)

    _render_hosts_block(doc, view, snapshot, warnings)
    _render_volumes_block(doc, view, snapshot, warnings)
    _render_presentations_block(doc, view, snapshot, warnings)


PROVISIONING_CHAPTER = Chapter(
    key=CH_PROVISIONING,
    title="Storage provisioning",
    render=render_provisioning,
)
