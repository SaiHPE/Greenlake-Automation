"""Pure Brocade FOS command-output parsers and port-map join (SPEC-032 R8, ADR 0034).

Single source of truth for parsing `switchshow`, `chassisshow`, `firmwareshow`, `fabricshow` and
`nsshow`/`nscamshow`. Pinned to captured FOS v9.2.0b1 output in `tests/fixtures/rack13_fabric/`.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from alletra_onboard.domain.shared import normalize_wwpn
from alletra_onboard.domain.zoning import NsDevice

_WWPN_COLON = re.compile(r"(?:[0-9a-fA-F]{2}:){7}[0-9a-fA-F]{2}")
_ARRAY_PORT_SYMB = re.compile(r"^(\S+) - (\d+:\d+:\d+) - ")
_PLACEHOLDER_HOSTNAMES = frozenset({"localhost", "smartstart", "ubuntu", "ubuntu-server"})

_SWITCHSHOW_PORT = re.compile(
    r"^\s*(\d+)\s+(\d+)\s+([0-9a-fA-F]{6})\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)(?:\s+(.*))?$",
)
_ZONING_ON = re.compile(r"ON\s*\(([^)]+)\)", re.IGNORECASE)
_EPORT_REMOTE = re.compile(r'((?:[0-9a-fA-F]{2}:){7}[0-9a-fA-F]{2})\s+"([^"]+)"')
_FABRICSHOW_ROW = re.compile(
    r'^\s*(\d+):\s+fffc[0-9a-fA-F]+\s+(\S+)\s+(\S+)\s+\S+\s+(>)?\s*"([^"]+)"',
)


@dataclass(frozen=True)
class SwitchPort:
    index: int
    port: int
    address: str            # 6 hex lowercase, e.g. "010000"
    media: str
    speed: str
    state: str
    proto: str
    port_type: str = ""     # "F-Port", "E-Port", ""
    connected_wwpn: str = ""  # normalized 16-hex for single-login F-Port
    is_npiv: bool = False   # True for "1 N Port + 1 NPIV public" style lines
    remote_wwn: str = ""    # normalized 16-hex for E-Port
    remote_name: str = ""   # quoted switch name for E-Port

    @property
    def area_key(self) -> str:
        """First four hex digits (domain + area) for joining with `nsshow` PID."""
        return self.address[:4].lower()


@dataclass(frozen=True)
class SwitchInfo:
    name: str = ""
    switch_type: str = ""
    domain: int | None = None
    wwn: str = ""
    effective_cfg: str = ""
    fabric_name: str = ""
    ports: tuple[SwitchPort, ...] = ()


@dataclass(frozen=True)
class ChassisInfo:
    serial_num: str = ""            # HPE serial ("Serial Num:")
    factory_serial_num: str = ""    # Brocade factory serial ("Factory Serial Num:")


@dataclass(frozen=True)
class FabricSwitch:
    domain: int
    wwn: str
    enet_ip: str
    name: str
    principal: bool = False


@dataclass(frozen=True)
class FabricShowInfo:
    fabric_name: str = ""
    switches: tuple[FabricSwitch, ...] = ()

    @property
    def by_domain(self) -> dict[int, FabricSwitch]:
        return {sw.domain: sw for sw in self.switches}


@dataclass(frozen=True)
class PortMapEntry:
    port: SwitchPort
    device: NsDevice | None = None


@dataclass(frozen=True)
class RemotePortEntry:
    """One online device logged into a remote switch of the same fabric (from `nscamshow`)."""

    domain: int
    switch_name: str
    port: str               # remote switch port index (e.g. "12"), or "" when absent
    speed: str              # e.g. "16G", or "" when older FOS omits it
    device: NsDevice


def _parse_port_tail(tail: str) -> tuple[str, str, bool, str, str]:
    """Return (port_type, connected_wwpn, is_npiv, remote_wwn, remote_name) from the port tail."""
    cleaned = tail.strip()
    if not cleaned or cleaned.startswith("("):
        return "", "", False, "", ""
    parts = cleaned.split(None, 1)
    port_type = parts[0]
    rest = parts[1].strip() if len(parts) > 1 else ""
    if port_type == "F-Port":
        if "npiv" in rest.lower():
            return port_type, "", True, "", ""
        if m := _WWPN_COLON.search(rest):
            return port_type, normalize_wwpn(m.group(0)), False, "", ""
        return port_type, "", False, "", ""
    if port_type == "E-Port":
        if m := _EPORT_REMOTE.search(rest):
            return port_type, "", False, normalize_wwpn(m.group(1)), m.group(2)
        if m := _WWPN_COLON.search(rest):
            return port_type, "", False, normalize_wwpn(m.group(0)), ""
    return port_type, "", False, "", ""


def _parse_switchshow_header(lines: list[str]) -> dict[str, str]:
    header: dict[str, str] = {}
    for line in lines:
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        header[key.strip()] = value.strip()
    return header


def parse_switchshow(text: str) -> SwitchInfo:
    """Parse `switchshow` header and port rows."""
    header_lines: list[str] = []
    ports: list[SwitchPort] = []
    in_ports = False
    for line in (text or "").splitlines():
        if not in_ports:
            if set(line.strip()) == {"="} and len(line.strip()) >= 10:
                in_ports = True
            else:
                header_lines.append(line)
            continue
        m = _SWITCHSHOW_PORT.match(line)
        if not m:
            continue
        port_type, wwpn, is_npiv, rem_wwn, rem_name = _parse_port_tail(m.group(8) or "")
        ports.append(
            SwitchPort(
                index=int(m.group(1)),
                port=int(m.group(2)),
                address=m.group(3).lower(),
                media=m.group(4),
                speed=m.group(5),
                state=m.group(6),
                proto=m.group(7),
                port_type=port_type,
                connected_wwpn=wwpn,
                is_npiv=is_npiv,
                remote_wwn=rem_wwn,
                remote_name=rem_name,
            ),
        )
    hdr = _parse_switchshow_header(header_lines)
    domain_raw = hdr.get("switchDomain", "")
    zoning_raw = hdr.get("zoning", "")
    cfg_match = _ZONING_ON.search(zoning_raw)
    wwn_raw = hdr.get("switchWwn", "")
    return SwitchInfo(
        name=hdr.get("switchName", ""),
        switch_type=hdr.get("switchType", ""),
        domain=int(domain_raw) if domain_raw.isdigit() else None,
        wwn=normalize_wwpn(wwn_raw) if wwn_raw else "",
        effective_cfg=cfg_match.group(1).strip() if cfg_match else "",
        fabric_name=hdr.get("Fabric Name", ""),
        ports=tuple(ports),
    )


def parse_chassisshow(text: str) -> ChassisInfo:
    """Parse `chassisshow`, reading only the `CHASSIS/WWN Unit` block (ignoring power supplies)."""
    in_chassis = False
    serial_num = ""
    factory_serial = ""
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped:
            if in_chassis:
                break
            continue
        if re.match(r"^CHASSIS/WWN\s+Unit:", stripped, re.IGNORECASE):
            in_chassis = True
            continue
        if not in_chassis:
            continue
        if re.match(r"^[A-Z][A-Z /]+\s+Unit:", stripped):
            break
        if ":" not in stripped:
            continue
        key, val = (p.strip() for p in stripped.split(":", 1))
        if key == "Serial Num":
            serial_num = val
        elif key == "Factory Serial Num":
            factory_serial = val
    return ChassisInfo(serial_num=serial_num, factory_serial_num=factory_serial)


def parse_firmwareshow(text: str) -> str:
    """Parse `firmwareshow` -> FOS version (e.g. 'v9.2.0b1'), or '' if absent."""
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].upper() == "FOS":
            return parts[1]
    return ""


def parse_fabricshow(text: str) -> FabricShowInfo:
    """Parse `fabricshow` -> fabric name and per-domain switch rows (IP, WWN, name, principal)."""
    fabric_name = ""
    switches: list[FabricSwitch] = []
    for line in (text or "").splitlines():
        if m := re.match(r"^\s*Fabric Name:\s*(.+?)\s*$", line):
            fabric_name = m.group(1)
        elif m := _FABRICSHOW_ROW.match(line):
            switches.append(
                FabricSwitch(
                    domain=int(m.group(1)),
                    wwn=normalize_wwpn(m.group(2)),
                    enet_ip=m.group(3),
                    principal=bool(m.group(4)),
                    name=m.group(5),
                ),
            )
    return FabricShowInfo(fabric_name=fabric_name, switches=tuple(switches))


def _host_identity(advertised: str) -> str:
    return "" if advertised.rstrip(".").split(".")[0].lower() in _PLACEHOLDER_HOSTNAMES else advertised


def _apply_ns_port_symb(device: NsDevice, value: str) -> None:
    device.port_symb = value.strip()
    if arr := _ARRAY_PORT_SYMB.match(device.port_symb):
        device.array_serial, device.array_nsp = arr.group(1), arr.group(2)


def _apply_ns_node_symb(device: NsDevice, value: str) -> None:
    device.node_symb = value.strip()
    if hn := re.search(r"\bHN:(\S+)", device.node_symb):
        device.host_name = _host_identity(hn.group(1))
    if os_ := re.search(r"\bOS:(.+)$", device.node_symb):
        device.os = os_.group(1).strip()


def _apply_ns_device_type(device: NsDevice, value: str) -> None:
    device.device_type = value.strip()


def _apply_ns_permanent_wwpn(device: NsDevice, value: str) -> None:
    device.permanent_wwpn = normalize_wwpn(value)


def _apply_ns_port_index(device: NsDevice, value: str) -> None:
    if value.strip().isdigit():
        device.port_index = int(value.strip())


def _apply_ns_link_speed(device: NsDevice, value: str) -> None:
    device.link_speed = value.strip()


_NS_FIELDS: tuple[tuple[re.Pattern[str], Callable[[NsDevice, str], None]], ...] = (
    (re.compile(r'PortSymb:\s*\[\d+\]\s*"(.*)"'), _apply_ns_port_symb),
    (re.compile(r'NodeSymb:\s*\[\d+\]\s*"(.*)"'), _apply_ns_node_symb),
    (re.compile(r"Device type:\s*(.+)"), _apply_ns_device_type),
    (re.compile(r"Permanent Port Name:\s*(\S+)"), _apply_ns_permanent_wwpn),
    (re.compile(r"Port Index:\s*(\d+)"), _apply_ns_port_index),
    (re.compile(r"Device [Ll]ink speed:\s*(\S+)"), _apply_ns_link_speed),
)


def parse_nameserver(text: str) -> dict[str, NsDevice]:
    """`nsshow`/`nscamshow` -> {normalized WWPN: NsDevice} for every ONLINE device."""
    devices: dict[str, NsDevice] = {}
    current: NsDevice | None = None
    for line in (text or "").splitlines():
        if re.match(r"\s*N\s+\S+;", line):
            parts = line.split(";")
            head_toks = parts[0].split()
            pid = head_toks[1].lower() if len(head_toks) >= 2 else ""
            wwpn = normalize_wwpn(parts[2]) if len(parts) > 2 else ""
            node_wwn = normalize_wwpn(parts[3]) if len(parts) > 3 else ""
            if len(wwpn) == 16:
                current = devices.setdefault(wwpn, NsDevice(wwpn=wwpn))
                current.pid = pid
                if len(node_wwn) == 16:
                    current.node_wwn = node_wwn
            else:
                current = None
            continue
        if current is None:
            continue
        for pattern, apply_field in _NS_FIELDS:
            if m := pattern.search(line):
                apply_field(current, m.group(1))
                break
    return devices


def parse_fabric_nameserver(nsshow_text: str, nscam_text: str = "") -> dict[str, NsDevice]:
    """Combined fabric-wide name server (`nsshow` local + `nscamshow` remote switches)."""
    if not nscam_text:
        return parse_nameserver(nsshow_text)
    if not nsshow_text:
        return parse_nameserver(nscam_text)
    return {**parse_nameserver(nscam_text), **parse_nameserver(nsshow_text)}


def parse_nscam_ports(
    nscam_text: str, fabric: FabricShowInfo | None = None,
) -> list[RemotePortEntry]:
    """Parse `nscamshow` remote-switch entries into port-map rows (skipping NPIV target shadows)."""
    if not (nscam_text or "").strip():
        return []
    by_domain = fabric.by_domain if fabric is not None else {}
    rows: list[RemotePortEntry] = []
    for dev in parse_nameserver(nscam_text).values():
        if dev.is_npiv_shadow or len(dev.pid) < 2:
            continue
        try:
            domain = int(dev.pid[:2], 16)
        except ValueError:
            continue
        sw = by_domain.get(domain)
        sw_name = sw.name if sw is not None and sw.name else f"Domain {domain}"
        port = str(dev.port_index) if dev.port_index is not None else ""
        rows.append(
            RemotePortEntry(
                domain=domain,
                switch_name=sw_name,
                port=port,
                speed=dev.link_speed,
                device=dev,
            ),
        )
    return rows


def join_switch_ports(switch: SwitchInfo, ns: dict[str, NsDevice]) -> list[PortMapEntry]:
    """Join `switchshow` ports with physical `nsshow` entries by PID[:4] == Address[:4].

    Never assumes port index equals FC area. Skips array NPIV shadow entries (one row per physical
    target login) and includes online E-Ports with `device=None`.
    """
    by_area: dict[str, list[NsDevice]] = {}
    for dev in ns.values():
        if dev.is_npiv_shadow or len(dev.pid) < 4:
            continue
        by_area.setdefault(dev.pid[:4].lower(), []).append(dev)

    rows: list[PortMapEntry] = []
    for port in switch.ports:
        if port.port_type == "E-Port" and port.state.lower() == "online":
            rows.append(PortMapEntry(port=port, device=None))
            continue
        for dev in by_area.get(port.area_key, ()):
            rows.append(PortMapEntry(port=port, device=dev))
    return rows
