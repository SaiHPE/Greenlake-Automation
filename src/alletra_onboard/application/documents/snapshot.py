"""AsBuiltSnapshot — immutable, versioned, secret-free snapshot of a run's as-built state.

Replaces `AsBuiltData` (ADR 0034, SPEC-032 R4). Built once by `collect.py` from read-only device
reads, the run's events and intent, saved as the `asbuilt_snapshot` artifact, and consumed by every
as-built document renderer without touching any device.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field

from alletra_onboard.domain.discovery import DiscoveryReport, EthernetPort
from alletra_onboard.domain.models import RunMode
from alletra_onboard.domain.replication import RcGroupDetail, ReplicationArrayView
from alletra_onboard.domain.snapshots import SnapshotArrayView
from alletra_onboard.domain.unified_file import FileReport

SCHEMA_VERSION: Final[int] = 1


class SwitchRead(BaseModel):
    """Read-only FOS command captures from one fabric switch (A = F1, B = F2)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str                                      # "A" | "B"
    host: str = ""
    outputs: dict[str, str] = Field(default_factory=dict)   # command -> raw text
    read_error: str = ""


class AsBuiltSnapshot(BaseModel):
    """Frozen, secret-free point-in-time snapshot from which every as-built document is rendered."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = SCHEMA_VERSION
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    mode: RunMode = RunMode.FULL_ONBOARDING
    selected_steps: list[str] = Field(default_factory=list)

    # Operator-supplied context
    customer: str = ""
    site: str = ""
    application_workload: str = ""
    purpose: str = ""

    # Array configuration facts (read-only CLI)
    name: str = ""
    model: str = ""
    serial_no: str = ""
    wwn: str = ""                    # array node WWN from `showport` (SPEC-032 R7)
    controller_nodes: str = ""
    os_version: str = ""
    drive_cages: str = ""
    cache_gb: str = ""
    nvme_ssd_disks: str = ""
    raw_capacity: str = ""
    raid: str = ""
    host_ports: str = ""
    mgmt_ip: str = ""
    netmask: str = ""
    gateway: str = ""
    ntp: str = ""
    dns: str = ""
    inventory: str = ""              # showinventory -csvtable, verbatim
    checkhealth: str = ""            # checkhealth -svc -detail, verbatim

    # Array-state listings (SPEC-002 / SPEC-024 / SPEC-025)
    showhost_d: str = ""
    showhostset: str = ""
    showvv: str = ""
    showvv_cpg: str = ""
    showvvset: str = ""
    showvlun_t: str = ""
    showvlun_a: str = ""
    showport: str = ""
    showport_iscsivlans: str = ""
    showport_par: str = ""
    showport_peer: str = ""
    read_errors: dict[str, str] = Field(default_factory=dict)

    # Per-fabric Brocade switch reads (SPEC-032 R6, R8): keys "A" and "B"
    switches: dict[str, SwitchRead] = Field(default_factory=dict)

    # Discovery report from `discover.completed` (SPEC-032 R8–R10)
    discovery: DiscoveryReport | None = None

    # Run records (event payloads, JSON-shaped; None when the step did not run)
    zoning_plan: dict[str, Any] | None = None
    zoning_report: dict[str, Any] | None = None
    zoning_rendered: dict[str, Any] | None = None
    zoning_apply: dict[str, Any] | None = None
    zoning_applies: list[dict[str, Any]] = Field(default_factory=list)
    provisioning_plan: dict[str, Any] | None = None
    provisioning_result: dict[str, Any] | None = None
    provisioning_applied_at: str = ""
    provisioning_removals: list[dict[str, Any]] = Field(default_factory=list)
    path_verification: dict[str, Any] | None = None

    # Replication (SPEC-018, SPEC-020, SPEC-021, BL-64)
    replication_tab: dict[str, Any] | None = None
    replication_report: dict[str, Any] | None = None
    replication_plan: dict[str, Any] | None = None
    replication_result: dict[str, Any] | None = None
    replication_removals_a: list[str] = Field(default_factory=list)
    replication_removals_b: list[str] = Field(default_factory=list)
    replication_applies: list[dict[str, Any]] = Field(default_factory=list)
    replication_applied_at: str = ""
    replication_primary: ReplicationArrayView | None = None
    replication_peer: ReplicationArrayView | None = None
    replication_peer_network: dict[str, str] = Field(default_factory=dict)
    replication_details: dict[str, RcGroupDetail] = Field(default_factory=dict)
    replication_details_errors: dict[str, str] = Field(default_factory=dict)
    link_check: dict[str, Any] | None = None
    failover_record: dict[str, Any] | None = None

    # Unified File (SPEC-028)
    file_ports: list[EthernetPort] = Field(default_factory=list)
    file_report: FileReport | None = None
    file_read_error: str = ""

    # Snapshots (SPEC-023)
    snapshots_tab: list[dict[str, Any]] | None = None
    snapshots_plan: dict[str, Any] | None = None
    snapshots_result: dict[str, Any] | None = None
    snapshots_applies: list[dict[str, Any]] = Field(default_factory=list)
    snapshots_applied_at: str = ""
    snapshots_view: SnapshotArrayView | None = None

    # Run command log (SPEC-019, output stripped)
    commands: list[dict[str, Any]] = Field(default_factory=list)

    # Handover status reads (SPEC-026)
    showdate: str = ""
    showalert_d: str = ""
    showsys_space: str = ""
    handover_read_at: datetime | None = None
    run_created_at: datetime | None = None

    # Device host-key / TLS fingerprints (ADR 0026)
    trusted_devices: list[dict[str, Any]] = Field(default_factory=list)

    # iSCSI VLANs (SPEC-024, ADR 0017)
    iscsi_network_rows: list[dict[str, Any]] = Field(default_factory=list)
    iscsi_set_up_in_run: list[tuple[str, int]] = Field(default_factory=list)
    iscsi_apply: dict[str, Any] | None = None
    iscsi_applies: list[dict[str, Any]] = Field(default_factory=list)

    # Peer ports (SPEC-025)
    peer_ports_rows: list[dict[str, Any]] = Field(default_factory=list)
    peer_ports_plan: dict[str, Any] | None = None
    peer_ports_result: dict[str, Any] | None = None
