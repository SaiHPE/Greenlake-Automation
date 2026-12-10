"""Generic HPE Alletra Storage MP B10000 Remote Copy (RCIP/RCFC) reference content.

Provides the structured reference sections, diagrams, CLI runbook, monitoring guidance,
official HPE documentation links, and blank sign-off tables for the Replication As-Built
document. Contains strictly generic HPE documentation content with zero customer identifiers.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from alletra_onboard.application.documents.asbuilt_docx import (
    add_bullet,
    add_figure,
    add_h1,
    add_h2,
    add_h3,
    add_para,
    add_table,
    add_table_caption,
)

ACRONYMS: tuple[tuple[str, str], ...] = (
    ("ACL", "Access Control Lists"),
    ("AD", "Active Directory"),
    ("ALUA", "Asymmetric Logical Unit Access"),
    ("API", "Application Programming Interface"),
    ("ATF", "Automatic Transparent Failover"),
    ("BOM", "Bill of Materials"),
    ("CPG", "Common Provisioning Group"),
    ("CR", "Change Request"),
    ("CSI", "Container Storage Interface"),
    ("DC", "Primary Data Center"),
    ("DDS", "Deduplication Data Store"),
    ("DNS", "Domain Name Service"),
    ("DR", "Disaster Recovery"),
    ("DRC", "Disaster Recovery Center (Secondary Site)"),
    ("DRS", "Distributed Resource Scheduler"),
    ("EKM", "External Key Manager"),
    ("FC", "Fibre Channel"),
    ("FQDN", "Fully Qualified Domain Name"),
    ("HA", "High Availability"),
    ("HBA", "Host Bus Adapter"),
    ("HLD", "High Level Design"),
    ("IO / IOPS", "Input/Output Operations per Second"),
    ("iLO", "Integrated Lights Out"),
    ("iSCSI", "Internet Small Computer Systems Interface"),
    ("JBOF", "Just a Bunch of Flash"),
    ("KMIP", "Key Management Interoperability Protocol"),
    ("LKM", "Local Key Manager"),
    ("LLD", "Low Level Design"),
    ("LUN", "Logical Unit Number"),
    ("ms", "Milliseconds"),
    ("MTU", "Maximum Transmission Unit"),
    ("NFS", "Network File System"),
    ("NMP", "Native Multipathing Plugin"),
    ("NTP", "Network Time Protocol"),
    ("NVMe", "Non-Volatile Memory Express"),
    ("NVMe-oF", "NVMe over Fabrics"),
    ("OS", "Operating System"),
    ("RAID", "Redundant Array of Independent Disks"),
    ("RCFC", "Remote Copy over Fibre Channel"),
    ("RCIP", "Remote Copy over IP"),
    ("RPO", "Recovery Point Objective"),
    ("RTO", "Recovery Time Objective"),
    ("SED", "Self-Encrypting Drive"),
    ("SMB", "Server Message Block"),
    ("SSL/TLS", "Secure Sockets Layer / Transport Layer Security"),
    ("UI", "User Interface"),
    ("VIP", "Virtual IP Address"),
    ("VLAN", "Virtual Local Area Network"),
    ("VM", "Virtual Machine"),
    ("VV", "Virtual Volume"),
)

_OUT_OF_SCOPE: tuple[str, ...] = (
    "Post-implementation ongoing operations, monitoring, and day-to-day management.",
    "Any firmware update related to HPE products post configuration completion.",
    "Additional Remote Copy configuration changes after project completion.",
    "Physical asset movement and relocation tasks.",
    "Structured cabling tasks from host or storage ports to patch panels.",
)

_PORT_DEFINITIONS: tuple[str, ...] = (
    "Each controller node includes a Chassis Discovery Module (CDM) to facilitate inter-enclosure operations.",
    "Admin Port (1Gb Base-T Ethernet) is dedicated to management access to the storage system.",
    "iLO Port (1Gb Base-T Ethernet) is used for out-of-band remote monitoring and troubleshooting.",
    "Service Port (Serial) is used for low-level troubleshooting and support access.",
    "iLO USB Port is used for local access and service operations via USB.",
    "7-Segment Display shows system status codes and node identifiers for quick diagnostics.",
    "Label persona displays the node type and model.",
    "Slot 1 is dedicated to Fibre Channel HBA host connectivity.",
    "Slot 2 is dedicated to backend NVMe enclosure connectivity.",
    "Slots 3 and 4 support host connectivity (FC or iSCSI), with Slot 4 ports 3 and 4 dedicated to RCIP.",
)


@dataclass(frozen=True)
class ReplicationContext:
    """Pair-specific labels used to tailor generic RCIP/RCFC sections without customer hardcoding."""

    primary_name: str
    secondary_name: str
    transport: str          # "IP" | "FC"
    mode_label: str         # e.g. "asynchronous periodic", "synchronous", "synchronous / asynchronous periodic"
    primary_rc_example: str
    secondary_rc_example: str
    sample_group: str
    sample_cpg: str


def _diagram_path(resource_dir: Path, filename: str) -> Path:
    return resource_dir / "diagrams" / filename


def render_acronyms(doc) -> None:
    add_h1(doc, "Acronyms and definitions")
    add_table_caption(doc, "Acronyms and definitions")
    add_table(doc, ["Acronym", "Definition"], [[a, d] for a, d in ACRONYMS], widths=[0.22, 0.78])


def render_introduction(doc, ctx: ReplicationContext) -> None:
    proto = "RCFC (Remote Copy over Fibre Channel)" if ctx.transport == "FC" else "RCIP (Remote Copy over IP)"
    short = "RCFC" if ctx.transport == "FC" else "RCIP"

    add_h1(doc, "Introduction")
    add_para(
        doc,
        f"This document outlines the architecture and live as-built configuration of HPE GreenLake for "
        f"Block Storage (HPE Alletra Storage MP B10000) deployed for <Customer Name> at <Site Location>, "
        f"implementing {proto} {ctx.mode_label} replication between {ctx.primary_name} and {ctx.secondary_name}.",
    )

    add_h2(doc, "Purpose")
    add_para(
        doc,
        f"The purpose of this document is to present the design, live configuration, and operational "
        f"procedures for {proto} replication between the primary and secondary storage arrays, providing guidance on:",
    )
    add_bullet(doc, "Establishing and managing Remote Copy replication between the primary site (DC) and secondary site (DRC).")
    add_bullet(doc, "Ensuring failover and failback readiness to support disaster recovery scenarios.")
    add_bullet(doc, "Validating that the storage environment meets business continuity and disaster recovery objectives.")

    add_h2(doc, "Scope")
    add_para(
        doc,
        f"The scope of this activity is to configure and validate {short} replication between the primary "
        f"HPE Alletra Storage MP B10000 array ({ctx.primary_name}) and the secondary array ({ctx.secondary_name}). "
        "Remote Copy targets, replication links, and Remote Copy groups are documented from live array reads, "
        "alongside failover and revert validation procedures.",
    )

    add_h2(doc, "Out of scope")
    add_para(doc, "The following items are out of scope for this deliverable:")
    for item in _OUT_OF_SCOPE:
        add_bullet(doc, item)

    add_h2(doc, "Assumptions and design constraints")
    if ctx.transport == "FC":
        add_bullet(doc, "Stable Fibre Channel ISL/SAN fabric connectivity exists between the primary and secondary sites within supported latency limits.")
        add_bullet(doc, "Dedicated FC Remote Copy ports on both storage arrays are zoned and online.")
    else:
        add_bullet(doc, "Stable IP network connectivity is available between the primary and secondary data centers to support RCIP replication traffic.")
        add_bullet(doc, "Dedicated storage ports (Slot 4, ports 3 and 4) are assigned to RCIP traffic and cannot be shared simultaneously with other protocols.")
    add_bullet(doc, "Network infrastructure provides sufficient bandwidth for replication workloads without sustained backlog.")
    add_bullet(doc, "Both storage arrays run compatible ArcusOS / HPE Alletra OS releases.")
    add_bullet(doc, "The secondary array has sufficient free capacity to accommodate all replicated volumes from the primary array.")
    add_bullet(doc, "Both arrays are synchronized to a common NTP time source for consistent scheduling and logging.")

    add_h2(doc, "Risks")
    add_bullet(doc, f"Replication over {short} depends on stable inter-site connectivity; high latency, packet loss, or link failure can interrupt synchronization and widen RPO.")
    add_bullet(doc, "During heavy write workloads or large change deltas, asynchronous replication may experience lag between primary and secondary sites.")
    add_bullet(doc, "Insufficient free capacity on the secondary array may cause replication to stall or fail once capacity thresholds are reached.")
    add_bullet(doc, "Changes to replication topology or volume membership without change control can disrupt disaster recovery readiness.")


def render_architecture(doc, ctx: ReplicationContext, resource_dir: Path) -> None:
    add_h1(doc, "HPE Alletra Storage MP B10000 architecture")

    add_h2(doc, "Hardware architecture and design")
    add_para(
        doc,
        "The HPE Alletra Storage MP B10000 is a disaggregated, all-active NVMe storage platform managed "
        "through HPE GreenLake. Separating controller compute nodes from NVMe drive enclosures enables "
        "independent scaling of performance and capacity while delivering end-to-end NVMe low latency and "
        "100% data availability with no single point of failure.",
    )
    add_para(
        doc,
        "Built on ArcusOS, the system uses fine-grained, system-wide striping across all nodes and drives "
        "and provides integrated Remote Copy replication supporting asynchronous periodic, synchronous, "
        "and synchronous long distance modes.",
    )
    add_figure(
        doc,
        _diagram_path(resource_dir, "alletra_mp_hw_architecture.jpeg"),
        "HPE Alletra Storage MP B10000 controller hardware architecture",
        width_inches=5.4,
    )

    add_h2(doc, "HPE Alletra Storage MP B10000 Remote Copy software")
    add_para(
        doc,
        "Remote Copy establishes a replication relationship between a primary (source) array and a "
        "secondary (target) array over IP (RCIP) or Fibre Channel (RCFC), providing failover, failback, "
        "and revert workflows for business continuity and disaster recovery.",
    )
    add_h3(doc, "Synchronous replication")
    add_bullet(doc, "Writes data to primary and secondary arrays simultaneously, maintaining zero-RPO consistency.")
    add_bullet(doc, "Suitable for metro distances and strict zero-data-loss SLAs with low inter-site round-trip latency.")

    add_h3(doc, "Synchronous long distance")
    add_bullet(doc, "Combines synchronous replication to a nearby secondary array with asynchronous periodic replication to a distant tertiary array.")
    add_bullet(doc, "Protects mission-critical workloads against both local and regional site outages.")

    add_h3(doc, "Asynchronous periodic replication")
    add_bullet(doc, "Replicates point-in-time snapshot deltas on a configurable schedule (defining the RPO).")
    add_bullet(doc, "Decouples host write acknowledgement from WAN latency, enabling long-distance replication.")

    add_h2(doc, "Cabling for Remote Copy")
    if ctx.transport == "FC":
        add_para(doc, "Prerequisites (RCFC):", bold=True)
        add_bullet(doc, "Dedicated Fibre Channel ports configured in peer/RCFC mode on each controller node.")
        add_bullet(doc, "Redundant FC SAN fabrics (Fabric A and Fabric B) interconnecting primary and secondary arrays.")
        add_bullet(doc, "Point-to-point fabric zoning between primary and secondary RCFC port WWNs.")
    else:
        add_para(doc, "Prerequisites (RCIP):", bold=True)
        add_bullet(doc, "Optical multimode fiber cable or supported DAC cable.")
        add_bullet(doc, "10GbE / 25GbE Ethernet interface card installed in Slot 4 on each controller node.")
        add_bullet(doc, "Dedicated RCIP ports (Slot 4, ports 3 and 4) cabled to redundant network switches.")
        add_para(doc, "Procedure:", bold=True)
        add_bullet(doc, "Locate the 10G/25G Ethernet interface card installed in Slot 4 on each controller node (ports 3 and 4 are dedicated to RCIP).")
        add_bullet(doc, "Connect optical fiber or DAC cabling from each dedicated RCIP port to the replication network switch.")
        add_bullet(doc, "Verify link state, IP reachability, and MTU consistency across both sites.")

    add_h2(doc, "Frontend view with port definition")
    for line in _PORT_DEFINITIONS:
        add_bullet(doc, line)
    add_figure(
        doc,
        _diagram_path(resource_dir, "alletra_mp_node_front.jpeg"),
        "HPE Alletra Storage MP B10000 controller node port layout",
        width_inches=5.8,
    )
    add_figure(
        doc,
        _diagram_path(resource_dir, "alletra_mp_enclosure_front.jpeg"),
        "HPE Alletra Storage MP B10000 base enclosure node view",
        width_inches=5.8,
    )


def render_async_design(doc, ctx: ReplicationContext, resource_dir: Path) -> None:
    add_h2(doc, "Asynchronous periodic replication design")
    intro = add_para(
        doc,
        f"In asynchronous periodic mode between {ctx.primary_name} (Primary) and {ctx.secondary_name} (Secondary):",
    )
    intro.paragraph_format.keep_with_next = True
    for text in (
        "Snapshots of source volumes are created at defined intervals to capture a consistent point-in-time state.",
        "The array tracks modified blocks between consecutive snapshots and transmits only delta changes to the secondary array.",
        "Host writes are acknowledged immediately by the primary array, minimizing latency impact on production workloads.",
        "The configured replication period determines the Recovery Point Objective (RPO).",
    ):
        b = add_bullet(doc, text)
        b.paragraph_format.keep_with_next = True
    add_figure(
        doc,
        _diagram_path(resource_dir, "alletra_mp_async_periodic.jpeg"),
        "HPE Alletra Storage MP asynchronous periodic replication flow",
        width_inches=5.4,
    )
