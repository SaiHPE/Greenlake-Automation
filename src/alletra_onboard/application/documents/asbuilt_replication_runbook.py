"""CLI reference, operational failover/failback runbook, monitoring, Appendix A guides, and sign-off
for the HPE Alletra Storage MP B10000 Replication (RCIP/RCFC) As-Built document."""

from __future__ import annotations

from alletra_onboard.application.documents.asbuilt_docx import (
    add_bullet,
    add_h1,
    add_h2,
    add_mono,
    add_para,
    add_table,
    add_table_caption,
)
from alletra_onboard.application.documents.asbuilt_replication_content import ReplicationContext

REFERENCE_GUIDES: tuple[tuple[str, str], ...] = (
    ("HPE Alletra Storage MP B10000 Architecture", "https://www.hpe.com/psnow/doc/a50008302enw"),
    (
        "HPE Alletra Storage MP B10000 Remote Copy Replication Guide",
        "https://support.hpe.com/hpesc/public/docDisplay?docId=sd00002425en_us&page=GUID-2C41BDE9-004A-4DC0-B96C-F52C953693FA.html",
    ),
    (
        "HPE Alletra Storage MP B10000 User Guide",
        "https://support.hpe.com/hpesc/public/docDisplay?docId=sd00004645en_us&docLocale=en_US",
    ),
    (
        "HPE Alletra Storage MP B10000: Microsoft Windows Server Implementation Guide",
        "https://support.hpe.com/hpesc/public/docDisplay?docId=sd00002429en_us&page=GUID-97FE4FBE-782D-456E-ADF3-04F7CF21D67E.html",
    ),
    (
        "HPE 3PAR / Alletra Command Line Interface Reference Guide",
        "https://support.hpe.com/hpesc/public/docDisplay?docId=sd00005325en_us&page=GUID-0CEFEFCF-149C-46B5-8892-896AF4F267CB.html&docLocale=en_US",
    ),
    ("HPE SPOCK (Single Point of Connectivity Knowledge)", "https://h20272.www2.hpe.com/spock/"),
    (
        "Using HPE GreenLake for Block Storage",
        "https://support.hpe.com/hpesc/public/docDisplay?docId=sd00003451en_us&docLocale=en_US",
    ),
    (
        "HPE Alletra Storage MP B10000: CLI Installation and Reference",
        "https://support.hpe.com/hpesc/public/docDisplay?docId=sd00002409en_us&page=GUID-FAF9DFBD-E5FE-4EC0-8C14-87E23AB4EAFF.html",
    ),
    (
        "HPE Alletra Storage MP B10000: Red Hat Enterprise Linux and Oracle Linux Implementation Guide",
        "https://support.hpe.com/hpesc/public/docDisplay?docId=sd00002430en_us&page=index.html",
    ),
)


def render_cli_reference(doc, ctx: ReplicationContext) -> None:
    add_h1(doc, "CLI configuration reference")
    add_para(
        doc,
        "Standard HPE Alletra Storage MP B10000 CLI commands for establishing Remote Copy targets, "
        "creating groups, admitting volumes, and managing replication schedules.",
    )
    proto = "FC" if ctx.transport == "FC" else "IP"
    add_para(doc, f"1. Start Remote Copy and define target on primary ({ctx.primary_name}):", bold=True)
    add_mono(
        doc,
        [
            "startrcopy",
            f"creatercopytarget {ctx.secondary_name} {proto} {ctx.primary_rc_example}",
            "# Syntax: creatercopytarget TARGET_ARRAY IP|FC N:S:P:PEER_ADDR ...",
        ],
    )
    add_para(doc, f"2. Start Remote Copy and define target on secondary ({ctx.secondary_name}):", bold=True)
    add_mono(
        doc,
        [
            "startrcopy",
            f"creatercopytarget {ctx.primary_name} {proto} {ctx.secondary_rc_example}",
            "showrcopy",
        ],
    )
    add_para(doc, "3. Create Remote Copy group and admit volumes:", bold=True)
    add_mono(
        doc,
        [
            f"creatercopygroup -usr_cpg {ctx.sample_cpg} {ctx.secondary_name}:{ctx.sample_cpg} "
            + f"{ctx.sample_group} {ctx.secondary_name}:periodic",
            f"admitrcopyvv -createvv SOURCE_VV {ctx.sample_group} {ctx.secondary_name}:TARGET_VV",
            f"setrcopygroup period 15m {ctx.secondary_name} {ctx.sample_group}",
            f"startrcopygroup {ctx.sample_group}",
        ],
    )
    add_para(doc, "4. Dismiss a volume from a Remote Copy group:", bold=True)
    add_mono(
        doc,
        [
            f"# Retain secondary volume:  dismissrcopyvv SOURCE_VV {ctx.sample_group}",
            f"# Remove secondary volume:  dismissrcopyvv -removevv SOURCE_VV {ctx.sample_group}",
        ],
    )


def render_operational_runbook(doc, ctx: ReplicationContext) -> None:
    add_h1(doc, "Operational runbook — failover, failback and group management")

    add_h2(doc, "Planned failover (primary site maintenance)")
    add_bullet(doc, "Stop replication cleanly from the primary array so the latest consistent delta completes.")
    add_bullet(doc, "Promote the secondary Remote Copy group to active read/write state at the DRC.")
    add_bullet(doc, "Redirect host I/O to secondary volumes during maintenance.")
    add_mono(
        doc,
        [
            f"# On primary ({ctx.primary_name}):",
            f"stoprcopygroup {ctx.sample_group}",
            f"# On secondary ({ctx.secondary_name}):",
            f"setrcopygroup failover {ctx.sample_group}",
            "showrcopy",
        ],
    )

    add_h2(doc, "Revert failover (discard secondary changes)")
    add_bullet(doc, "Reverses a manual or test failover and restores original production roles (Primary at DC, Secondary at DRC).")
    add_bullet(doc, "Host writes made at the secondary site during testing are discarded; DR status returns to Normal.")
    add_mono(
        doc,
        [
            f"# On secondary ({ctx.secondary_name}):",
            f"setrcopygroup reverse -local -current {ctx.sample_group}",
        ],
    )

    add_h2(doc, "Unplanned failover (primary site failure)")
    add_bullet(doc, "Triggered when the primary array becomes unavailable; secondary volumes are promoted to read/write.")
    add_bullet(doc, "Hosts are mounted at the secondary site; possible data loss is bounded by the last completed sync (RPO).")
    add_mono(
        doc,
        [
            f"# On secondary ({ctx.secondary_name}):",
            f"setrcopygroup failover {ctx.sample_group}",
            "showrcopy",
        ],
    )

    add_h2(doc, "Failback (retain secondary changes and return to primary)")
    add_bullet(doc, "Executed once the primary site is restored and stable while workloads run on the secondary array.")
    add_bullet(doc, "Reverses replication direction (DRC to DC), performs delta synchronization, then restores normal DC-to-DRC roles.")
    add_mono(
        doc,
        [
            f"# On secondary ({ctx.secondary_name}):",
            f"setrcopygroup recover {ctx.sample_group}",
            f"syncrcopy {ctx.sample_group}",
            f"setrcopygroup restore {ctx.sample_group}",
            "showrcopy",
        ],
    )

    add_h2(doc, "Deleting a Remote Copy group")
    add_para(
        doc,
        "Deleting a Remote Copy group removes the replication relationship and synchronization schedule "
        "while leaving the underlying virtual volumes intact on both arrays.",
    )
    add_mono(
        doc,
        [
            f"# On primary ({ctx.primary_name}):",
            f"stoprcopygroup {ctx.sample_group}",
            f"dismissrcopyvv SOURCE_VV {ctx.sample_group}",
            f"removercopygroup {ctx.sample_group}",
            "showrcopy",
        ],
    )

    add_h2(doc, "Remote Copy lifecycle summary")
    add_bullet(doc, "Create Remote Copy group: validate links and connectivity first, then define replication mode and target CPGs.")
    add_bullet(doc, "Add volumes: admitting a volume triggers initial synchronization followed by periodic or synchronous updates.")
    add_bullet(doc, "Remove Remote Copy group: stop the group and dismiss all member volumes before removing the group definition.")


def render_monitoring(doc) -> None:
    add_h1(doc, "Monitoring and observability model")
    add_para(
        doc,
        "Configure event notifications and alerting on both primary and secondary HPE Alletra Storage MP "
        "B10000 arrays (via HPE Data Services Cloud Console and local alert forwarding) covering:",
    )
    add_bullet(doc, "Replication link failures and link degradation.")
    add_bullet(doc, "Remote Copy group state transitions and errors.")
    add_bullet(doc, "Volume synchronization failures or stale targets.")
    add_bullet(doc, "Asynchronous replication backlog and RPO threshold breaches.")


def render_appendix_and_signoff(doc) -> None:
    add_h1(doc, "Appendix A — Reference guides")
    add_table_caption(doc, "Official HPE Alletra Storage MP B10000 reference documentation")
    add_table(
        doc,
        ["Documentation", "Link"],
        [[title, url] for title, url in REFERENCE_GUIDES],
        widths=[0.42, 0.58],
    )

    add_h1(doc, "Sign-off")
    add_para(
        doc,
        "Signing below confirms receipt and review of this HPE Alletra Storage MP B10000 Replication As-Built document.",
    )
    add_table_caption(doc, "Document sign-off")
    add_table(
        doc,
        ["Role", "Name", "Title", "Date", "Signature"],
        [
            ["HPE Delivery Lead", "", "", "", ""],
            ["HPE Technical Consultant", "", "", "", ""],
            ["Customer Project Manager", "", "", "", ""],
            ["Customer Storage / IT Lead", "", "", "", ""],
        ],
        widths=[0.22, 0.22, 0.22, 0.14, 0.20],
    )
