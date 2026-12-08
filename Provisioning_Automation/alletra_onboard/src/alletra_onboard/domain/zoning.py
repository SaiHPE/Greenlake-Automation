"""Zoning-context models: the array-side zoning VERIFY report and the read-only assisted zoning
PLAN (ADR 0004 — the tool never writes to the switch).
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

from alletra_onboard.domain.shared import Fabric


class ExpectedZone(BaseModel):
    fabric: Fabric
    switch_host: str
    name: str               # computed zone name
    host_wwpn: str          # normalized
    array_wwpn: str         # normalized
    present: bool = False    # already in the switch's active config?


class ZoneRemediation(BaseModel):
    """The exact, additive commands to create the missing zones on one fabric (preview before apply)."""

    fabric: Fabric
    switch_host: str
    cfg_name: str           # the active config the zones are added to
    commands: list[str]     # alicreate / zonecreate / cfgadd / cfgenable (never cfgsave-alone)


class ZoningReport(BaseModel):
    expected: list[ExpectedZone] = Field(default_factory=list[ExpectedZone])
    remediations: list[ZoneRemediation] = Field(default_factory=list[ZoneRemediation])
    proper: bool = False     # every expected host zoned on both fabrics, none unverified
    # Hosts confirmed zoned on BOTH fabrics. This is the provisioning gate (ADR 0012): the run
    # proceeds for these and excludes the rest by name, rather than one global pass/fail. A partly
    # racked cluster is the normal case — on 2026-08-31, .136 was zoned and provisionable while .47
    # and .86 were not, and a global gate blocked the whole run.
    zoned_hosts: list[str] = Field(default_factory=list)
    # Expected hosts the array could NOT confirm on EITHER fabric — could be "not zoned" OR the host
    # is simply offline/not logged in (the array can't tell the two apart). Surfaced, never silently
    # passed; confirm the host is up, or cross-check the switch/ESXi.
    unverified_hosts: list[str] = Field(default_factory=list)
    # iSCSI-only hosts -> the array ports their IQN is logged in on ([] = not logged in). No zone needed.
    iscsi_hosts: dict[str, list[str]] = Field(default_factory=dict)
    source: str = "array"    # 'array' (showportdev ns) — verification needs no switch
    notes: list[str] = Field(default_factory=list)
    error: str | None = None


class NsDevice(BaseModel):
    """One device from the fabric name server (`nsshow` local / `nscamshow` remote) — the ONLY view
    that sees unzoned-but-online devices, and richer than we first assumed. Measured on live VZ
    switches (tests/fixtures/vz_fabric): NodeSymb carries the HOST's own name and OS
    (``HN:DL360G11D24U25 OS:VMware ESXi 8.0.3``), an array port's PortSymb carries its serial and
    n:s:p (``SGHD44LQLS - 0:3:1 - HPE64004-B``), and Device type classifies initiator vs target
    outright — so the zoning builder can identify hosts from the switch alone, without vCenter
    (which on a vault network is routinely unreachable, and names hosts by IP anyway).

    TRAP the model exists to make unmissable: every FC-NVMe-capable array port registers TWICE —
    the physical FCP entry plus an ``NPIV Target`` shadow with its own WWPN. Zones must pair
    physical ports only; use the ``is_physical_*`` properties, never bare membership."""

    wwpn: str                   # normalized (16 hex)
    pid: str = ""               # 6-hex FC port ID from nsshow/nscamshow (lowercase, e.g. "010000")
    node_wwn: str = ""          # normalized (16 hex) node WWN from nsshow/nscamshow
    device_type: str = ""       # raw: "Physical Initiator" | "Physical Target" | "NPIV Target" | ...
    port_symb: str = ""
    node_symb: str = ""
    permanent_wwpn: str = ""    # an NPIV entry points at its physical port here (normalized)
    host_name: str = ""         # from NodeSymb "HN:<name>" ("" when not advertised)
    os: str = ""                # from NodeSymb "OS:<text>"
    array_serial: str = ""      # from an array port's PortSymb ("" for hosts)
    array_nsp: str = ""         # n:s:p from the same ("" for hosts)
    port_index: int | None = None  # from "Port Index: <N>" in nsshow/nscamshow
    link_speed: str = ""        # from "Device [Ll]ink speed: <speed>" in nsshow/nscamshow

    @property
    def is_npiv(self) -> bool:
        return "npiv" in self.device_type.lower() or (
            bool(self.permanent_wwpn) and self.permanent_wwpn != self.wwpn
        )

    @property
    def is_npiv_initiator(self) -> bool:
        """Blade / Synergy / Access Gateway host login over NPIV (real host, not an array shadow)."""
        return self.device_type.strip().lower() == "npiv initiator" and not self.array_nsp

    @property
    def is_npiv_shadow(self) -> bool:
        """Array FC-NVMe NPIV shadow entry (never a physical port or real host login)."""
        return self.is_npiv and not self.is_npiv_initiator

    @property
    def is_physical_initiator(self) -> bool:
        return "initiator" in self.device_type.lower() and not self.is_npiv

    @property
    def is_physical_target(self) -> bool:
        return "target" in self.device_type.lower() and not self.is_npiv


class AliasedWwpn(BaseModel):
    """One WWPN in the zoning plan — a host HBA port or an array target port — with the alias(es) the
    switch already has for it (there can be several on a shared fabric) and a suggested alias to
    pre-fill (the convention-matching existing one, else empty for the operator to type). See ADR 0004."""

    wwpn: str                                   # normalized (16 hex)
    display: str                                # colon-lowercase (Brocade form)
    role: Literal["host", "array"]
    fabric: str = ""                            # "F1" | "F2" | "" (offline / on neither fabric)
    nsp: str = ""                               # array target port n:s:p ("" for a host)
    node: int | None = None                     # array controller node (from n:s:p); None for a host
    host_name: str = ""                         # owning host ("" for an array port, or a host that
    #                                             advertises no name — QLogic HBAs publish no HN:)
    host_source: str = ""                       # where the host identity came from:
    #                                             "vcenter" | "sheet" (Hosts tab) | "array" (showhost -d)
    #                                             | "switch" (declared switch's local NS) | "" (array port)
    os: str = ""                                # host OS where a source reports one ("" otherwise)
    placed_on_switch: str = ""                  # a host reached via nscamshow: the REMOTE switch in this
    #                                             fabric it is plugged into ("" = the declared switch)
    existing_aliases: list[str] = Field(default_factory=list)  # every alias the switch has for this WWPN
    suggested_alias: str = ""                   # pre-fill: the convention match among EXISTING aliases,
    #                                             else "" — the render fallback, so an unnamed pair is
    #                                             reported, never invented
    proposed_alias: str = ""                    # UI pre-fill ONLY when no alias exists: a name built from
    #                                             the HPE convention (<host>_hba<n> / <serial>_N<n>S<s>P<p>),
    #                                             FOS-safe. Never used by render_commands as a fallback.
    caution: str = ""                           # non-empty = select knowingly (e.g. an RCFC/Peer-labelled
    #                                             array port: usually replication, but proven live to
    #                                             carry host logins — flagged, never hard-dropped)


class FabricZonePlan(BaseModel):
    """The plan for one fabric: the host + array WWPNs present on it, and the SIST pairs to zone.

    `pairs` is every CANDIDATE (host, array) pair; `already_zoned` is the subset the fabric's
    effective configuration already permits (both WWPNs share a zone). The DELTA — what the
    command preview may create — is pairs minus already_zoned. On a fully-zoned bed (VZ) that
    delta is empty and the preview must emit NOTHING: proposing zones that already exist against
    a production config is the failure mode this field exists to prevent (ADR 0004)."""

    fabric: str                                 # "F1" | "F2"
    switch_host: str
    active_cfg: str = ""                        # e.g. F1_CFG (from cfgshow Effective)
    switch_name: str = ""                       # switchshow switchName of the declared switch
    fabric_name: str = ""                       # fabricshow "Fabric Name" ("" when unnamed / unread)
    switch_count: int = 0                       # switches in this fabric per fabricshow (0 = unread)
    hosts: list[AliasedWwpn] = Field(default_factory=list[AliasedWwpn])        # host HBA ports on this fabric
    array_ports: list[AliasedWwpn] = Field(default_factory=list[AliasedWwpn])  # array target ports online on this fabric
    pairs: list[tuple[str, str]] = Field(default_factory=list[tuple[str, str]])    # (host_wwpn, array_wwpn) single-init-single-target
    already_zoned: list[tuple[str, str]] = Field(default_factory=list[tuple[str, str]])  # subset of pairs the active cfg covers
    # "<host_wwpn>|<array_wwpn>" -> the effective zone name(s) that cover that pair. The operator's
    # first question on the live screen was "zoned by which zone?" — the answer was in the cfgshow we
    # had already read and thrown away.
    zone_names: dict[str, list[str]] = Field(default_factory=dict)
    defined_names: list[str] = Field(default_factory=list)  # every alias/zone/cfg name the switch defines
    # SPEC-025 R7: the peer-port block, its own command set. This array's peer ports (the WWPN read after
    # the change) and the source array's ports on this fabric, the (peer, source) pairs from the sheet with
    # both in this fabric's name server, and those an effective zone already covers.
    peer_ports: list[AliasedWwpn] = Field(default_factory=list[AliasedWwpn])
    sources: list[AliasedWwpn] = Field(default_factory=list[AliasedWwpn])
    peer_pairs: list[tuple[str, str]] = Field(default_factory=list[tuple[str, str]])
    peer_already_zoned: list[tuple[str, str]] = Field(default_factory=list[tuple[str, str]])


class ZoningPlan(BaseModel):
    """The read-only assisted zoning plan (ADR 0004): per-fabric host↔array SIST pairs + aliases, for
    the operator to name and either copy-paste or apply via the opt-in Brocade apply path (ADR 0033)."""

    fabrics: list[FabricZonePlan] = Field(default_factory=list[FabricZonePlan])
    offline_hosts: list[str] = Field(default_factory=list)  # host "name (wwpn)" on no fabric -> cable+power
    notes: list[str] = Field(default_factory=list)
    error: str | None = None
    # Each switch's effective zones as read ({switch: {zone: [WWPNs]}}, None for a switch that could not
    # be read), for the peer-port plan's note on a free port still zoned (SPEC-025 R3). Kept off the event
    # payload: a production fabric has hundreds.
    active_zones: dict[str, dict[str, list[str]] | None] = Field(default_factory=dict, exclude=True)


class FabricZoningApplyPlan(BaseModel):
    """Opt-in Brocade FOS switch apply plan for one fabric (ADR 0033)."""

    fabric: Fabric
    switch_host: str
    active_cfg: str
    aliases: dict[str, str] = Field(default_factory=dict)
    zones: dict[str, tuple[str, str]] = Field(default_factory=dict)
    commands: list[str] = Field(default_factory=list)
    removals: list[str] = Field(default_factory=list)


class ZoningApplyPlan(BaseModel):
    """Approved Brocade FOS switch apply plan across fabrics (ADR 0033)."""

    plan_id: str = ""
    fabrics: list[FabricZoningApplyPlan] = Field(default_factory=list[FabricZoningApplyPlan])


class ZoningCommandOutcome(BaseModel):
    """Outcome of one Brocade FOS write command sent during opt-in switch apply."""

    command: str
    status: Literal["created", "failed", "aborted"]
    detail: str = ""


class FabricZoningApplyResult(BaseModel):
    """Outcome of opt-in zoning apply on one Brocade fabric switch."""

    fabric: Fabric
    switch_host: str
    active_cfg: str
    status: Literal["applied", "failed", "skipped"]
    error: str | None = None
    outcomes: list[ZoningCommandOutcome] = Field(default_factory=list[ZoningCommandOutcome])
    verified_zones: list[str] = Field(default_factory=list)
    missing_zones: list[str] = Field(default_factory=list)
    transaction_aborted: bool = False
    removals: list[str] = Field(default_factory=list)


class ZoningApplyResult(BaseModel):
    """Outcome of opt-in Brocade FOS zoning apply across fabrics."""

    plan_id: str = ""
    fabrics: list[FabricZoningApplyResult] = Field(default_factory=list[FabricZoningApplyResult])
    error: str | None = None


# Brocade FOS zone-object names (FOS Command Reference, aliCreate/zoneCreate): first character a
# letter or digit; then letters, digits, `_`, `-`, `$`, `^`; case-sensitive; zone names ≤ 64.
# `-`, `$`, `^` and a leading digit are "enhanced" names that need EVERY switch in the fabric on
# FOS 8.1.0+ — an older switch joining segments the fabric — so they are legal-but-warned.
_FOS_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-$^]*$")
_FOS_ENHANCED = re.compile(r"^[0-9]|[-$^]")
FOS_NAME_MAX = 64


def fos_name_problem(name: str) -> str:
    """Why FOS would REJECT this alias/zone name ("" = acceptable). Rejection is the only thing that
    stops a render; portability concerns are `fos_name_warning`."""
    if not name:
        return "is empty"
    if len(name) > FOS_NAME_MAX:
        return f"is {len(name)} characters; FOS allows {FOS_NAME_MAX}"
    if not _FOS_NAME.match(name):
        bad = sorted({c for c in name if not re.match(r"[A-Za-z0-9_\-$^]", c)})
        return "contains " + ", ".join(repr(c) for c in bad) + " — FOS names allow letters, digits and _ (- $ ^ on FOS 8.1+)"
    return ""


def fos_name_warning(name: str) -> str:
    """A legal name that is not portable to every fabric ("" = plain)."""
    if name and not fos_name_problem(name) and _FOS_ENHANCED.search(name):
        return "uses - $ ^ or starts with a digit: every switch in the fabric must run FOS 8.1.0 or later"
    return ""


def fos_name_suggestion(name: str) -> str:
    """SPEC-010 R3: the closest name FOS accepts — every run of rejected characters folded to `_`, edges
    trimmed, a leading `a` when nothing legal starts it, cut to FOS_NAME_MAX. Idempotent on a valid name."""
    if name and not fos_name_problem(name):
        return name
    folded = re.sub(r"[^A-Za-z0-9_\-$^]+", "_", name or "").strip("_-$^")
    if not folded or not re.match(r"[A-Za-z0-9]", folded):
        folded = "a" + folded
    return folded[:FOS_NAME_MAX]


def _fos_safe(text: str) -> str:
    """Fold arbitrary text (an IP, a DNS name, a serial) into a plain FOS name fragment."""
    return re.sub(r"[^A-Za-z0-9]+", "_", text or "").strip("_")


def proposed_array_alias(nsp: str, wwpn: str, serial: str) -> str:
    """A UI pre-fill for an array port that has NO alias on the switch, from the HPE field convention
    (ADR 0004): ``<serial>_N<n>S<s>P<p>``. Always FOS-plain (letters, digits, underscore; starts with
    a letter) and ≤ 64 characters."""
    parts = nsp.split(":")
    code = "N{}S{}P{}".format(*parts) if len(parts) == 3 else _fos_safe(wwpn)[-6:]
    name = f"{_fos_safe(serial) or 'array'}_{code}"
    if not name[0].isalpha():
        name = "array_" + name
    return name[:FOS_NAME_MAX]


def proposed_host_alias(host_name: str, wwpn: str, hba_index: int) -> str:
    """A UI pre-fill for a host HBA port that has NO alias on the switch, from the HPE field convention
    (ADR 0004): ``<host>_hba<n>``. Always FOS-plain (letters, digits, underscore; starts with a letter)
    and ≤ 64 characters."""
    base = _fos_safe(host_name) or f"host_{wwpn[-4:].lower()}"
    name = f"{base}_hba{hba_index}"
    if not name[0].isalpha():
        name = "host_" + name
    return name[:FOS_NAME_MAX]


def suggest_alias(existing: list[str], role: str, nsp: str, alias_freq: dict[str, int]) -> str:
    """Pre-fill: prefer an alias UNIQUELY bound to this WWPN — the real per-device name. A *shared* alias
    (bound to many WWPNs on a busy fabric, e.g. `winhost_fc_port_2`, `sy480g108wlrb_0012`) is junk and
    must NOT be suggested: if two hosts share one, their single-init-single-target zone names collide.
    Among the unique candidates, prefer the convention match (the array port's n:s:p code). Else "" so
    the operator types it."""
    if not existing:
        return ""
    pool = [alias for alias in existing if alias_freq.get(alias, 1) <= 1] or existing
    if role == "array" and nsp:
        parts = nsp.split(":")
        code = "N{}S{}P{}".format(*parts) if len(parts) == 3 else ""   # 0:3:1 -> N0S3P1
        digits = "".join(parts)                                        # 031
        for alias in pool:
            if (code and code.lower() in alias.lower()) or (digits and digits in alias):
                return alias
    return pool[0]
