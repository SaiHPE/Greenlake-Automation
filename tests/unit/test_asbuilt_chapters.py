"""Phase B chapter, composer, oracle, determinism and customer-string guard tests (SPEC-032)."""

from __future__ import annotations

import hashlib
import io
import re
import subprocess
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from xml.etree import ElementTree as ET

import docx
import pytest
from docx.oxml.ns import qn
from pydantic import ValidationError

from alletra_onboard.application.documents.chapters.fabric import build_fabric_view
from alletra_onboard.application.documents.chapters.front_matter import PROPRIETARY_NOTICE_TEXT
from alletra_onboard.application.documents.chapters.provisioning import build_provisioning_view
from alletra_onboard.application.documents.chapters.zoning import build_zoning_view
from alletra_onboard.application.documents.compose import render_document
from alletra_onboard.application.documents.snapshot import AsBuiltSnapshot, SwitchRead
from alletra_onboard.domain.asbuilt import (
    CHAPTER_ORDER,
    DOCUMENT_TITLES,
    DocumentKind,
    DocumentPlan,
    documents_for,
)
from alletra_onboard.domain.discovery import (
    ArrayPort,
    DiscoveredHost,
    DiscoveryReport,
    HostHba,
)
from alletra_onboard.domain.fabric_parse import parse_nameserver
from alletra_onboard.domain.workflow import RunMode

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
RACK13_FABRIC = FIXTURES / "rack13_fabric"
RACK13_ARRAY = FIXTURES / "rack13_array"
RESOURCES = Path(__file__).resolve().parents[2] / "src" / "alletra_onboard" / "resources"

# SHA-256 digests of forbidden lowercase customer/site tokens (SPEC-032 R14).
_FORBIDDEN_TOKEN_HASHES = frozenset({
    "ab877737b6081bd1adaf7cae0f5d18f34c5a8523e399bd672e0f80de2b95a502",
    "5c2e98a082a1eeca5678de6f2ec866342efde86141d61b3de379ab22dc400d59",
    "0e073a66ac24cdc352f2bc92a25740bb5847f0dc1deccbef6ef499ecbfc7605f",
    "3c42315799a4f819ba7216dcca339238a3775ec7bf29cc595c35fa236cc2dba0",
    "ea16ae47df7ad25b43fbe2f66633c5359b7fd479f569a4e5137342c48f32a6af",
    "5cce3b6d017120f67b3af365328a2e9fabd0ffc25cbc3a6a77701ccae0bd7c9f",
    "389091d8a6de9aef4aa25d289ff672eb128e6a2be83175f592b5db199a10ecfd",
    "1d0f333786d9cf45f21958c147391d3f036b2688e237a4a02c2222f48b0e48a7",
    "25ef9410cf9ed7246ea5643306a9c505d6d14806e5cdbd7f3dffd19d74b99fb4",
    "a9515333a42b14bae1689f106208602929dec477b70c67fd884467f0d26d83b7",
    # Reference RCIP delivery customer/site/consultant tokens
    "1fdad2368ebc8630a551da1c1093e2743ad0d8500907910595c3d4778138b9ce",
    "9b4c2bb6c65a4528357401e35de2f5eac7b4973180321054c15ccdee62a44444",
    "de98b4200dfa60bbd178edb6d0c059aa816a32f7310bc97f0ff69e600de35ea9",
    "c743b065a7f3350f747691bc27b92a531f8311faf37b59ff6387317902667305",
    "b14a3af45674f09b34b16e2e8bb27f58c771b7612f38ae9f34936e685921db4e",
    "1fececc22ab8ab866877df6a7ed1f08bd462961c82a71359b73863f7ebcc3f7e",
    "76ce4ca8c8c15a3deb50bbaa49993266fa9856d714eadf93cdad45cb07771a1d",
    "3d814ef4908729e02b65b47f8e0c0ed6bd8042fbeb22fb83857220537ceaec12",
    "0444cd60409a5f33ef0d4b65e80d72b832199db764138264f981c66d1a3aea45",
})


def _rack13_switch_reads() -> dict[str, SwitchRead]:
    out: dict[str, SwitchRead] = {}
    for label, prefix, ip in (("A", "F1", "10.132.30.38"), ("B", "F2", "10.132.30.40")):
        outputs = {
            cmd: (RACK13_FABRIC / f"{prefix}_{cmd}_2026-12-01.txt").read_text(encoding="utf-8")
            for cmd in ("switchshow", "nsshow", "fabricshow", "chassisshow", "firmwareshow")
        }
        out[label] = SwitchRead(label=label, host=ip, outputs=outputs)
    return out


def _rack13_snapshot(
    *,
    mode: RunMode = RunMode.BOTH,
    selected_steps: list[str] | None = None,
    switches: dict[str, SwitchRead] | None = None,
    discovery: DiscoveryReport | None = None,
) -> AsBuiltSnapshot:
    return AsBuiltSnapshot(
        generated_at=datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
        mode=mode,
        selected_steps=selected_steps or [],
        customer="Example Corp",
        site="Lab DC-1",
        application_workload="VMware vSphere",
        purpose="Primary block storage",
        name="AlletraMP_Rack13",
        serial_no="CZ2D2K014S",
        wwn="2FF70002AC02D495",
        model="HPE Alletra Storage MP B10000",
        mgmt_ip="10.132.30.100",
        netmask="255.255.255.0",
        gateway="10.132.30.1",
        os_version="10.5.0",
        controller_nodes="2",
        showhost_d=(RACK13_ARRAY / "showhost_d.txt").read_text(encoding="utf-8"),
        showhostset=(RACK13_ARRAY / "showhostset.txt").read_text(encoding="utf-8"),
        showvv=(RACK13_ARRAY / "showvv.txt").read_text(encoding="utf-8"),
        showvvset=(RACK13_ARRAY / "showvvset.txt").read_text(encoding="utf-8"),
        showvlun_t=(RACK13_ARRAY / "showvlun_t.txt").read_text(encoding="utf-8"),
        showvlun_a=(RACK13_ARRAY / "showvlun_a.txt").read_text(encoding="utf-8"),
        switches=_rack13_switch_reads() if switches is None else switches,
        discovery=discovery,
    )


def _open_docx(raw: bytes):
    return docx.Document(io.BytesIO(raw))


def _headings(doc) -> list[tuple[str, str]]:
    return [
        (p.style.name or "", p.text.strip())
        for p in doc.paragraphs
        if (p.style.name or "").startswith("Heading ") and p.text.strip()
    ]


def _table_headers(doc) -> list[tuple[str, ...]]:
    return [tuple(c.text.strip() for c in t.rows[0].cells) for t in doc.tables if t.rows]


# ------------------------------------------------------------------ layout contract per DocumentKind

@pytest.mark.parametrize(
    ("kind", "expected_h1", "expected_headers"),
    [
        (
            DocumentKind.INITIALISATION,
            ["Document revision history", "Proprietary notice", "Executive summary", "Alletra configuration"],
            [
                ("Change request #", "Document version", "Date", "Prepared / modified by", "Reviewed by", "Approved by", "Section and text revised"),
                ("Parameter", "Value"),
            ],
        ),
        (
            DocumentKind.DISCOVERY_ZONING_PROVISIONING,
            ["Document revision history", "Proprietary notice", "Executive summary", "Alletra configuration", "SAN fabric", "SAN zoning", "Storage provisioning"],
            [
                ("Field", "Value"),
                ("Port", "Speed", "State", "Connected WWPN", "Identified as"),
                ("Server", "HBA", "WWPN", "Fabric", "Alletra ports seen"),
                ("Name", "Serial number", "WWNN"),
                ("Host ID", "Host name", "Serial number", "Rack", "U location"),
                ("ID", "Host name", "Persona", "HBA WWPN"),
                ("ID", "Host set name", "Host members"),
                ("Volume", "Provisioning", "Dedup", "Compression", "Size (GiB)", "CPG", "Snapshots", "VV set"),
                ("LUN ID", "Volume or volume set", "Host or host set", "Size"),
                ("LUN", "Volume", "Presented to", "Active paths"),
            ],
        ),
        (
            DocumentKind.REPLICATION,
            [
                "Document revision history",
                "Proprietary notice",
                "Acronyms and definitions",
                "Introduction",
                "HPE Alletra Storage MP B10000 architecture",
                "Remote Copy configuration",
                "CLI configuration reference",
                "Operational runbook — failover, failback and group management",
                "Monitoring and observability model",
                "Appendix A — Reference guides",
                "Sign-off",
            ],
            [
                ("Change request #", "Document version", "Date", "Prepared / modified by", "Reviewed by", "Approved by", "Section and text revised"),
                ("Acronym", "Definition"),
                ("Parameter", "Primary array", "Secondary array"),
                ("Documentation", "Link"),
                ("Role", "Name", "Title", "Date", "Signature"),
            ],
        ),
    ],
)
def test_layout_contract_per_document_kind(kind: DocumentKind, expected_h1: list[str], expected_headers: list[tuple[str, ...]]):
    snap = _rack13_snapshot(
        mode=RunMode.CUSTOM,
        selected_steps=["greenlake", "discover", "ports", "zoning", "provision", "replicate", "failover_test", "verify", "asbuilt"],
    )
    plans = {p.kind: p for p in documents_for(snap.mode, snap.selected_steps)}
    plan = plans[kind]
    raw, _warnings = render_document(plan, snap)
    doc = _open_docx(raw)

    h1 = [text for style, text in _headings(doc) if style == "Heading 1"]
    for heading in expected_h1:
        assert heading in h1, f"{kind.value}: missing H1 {heading!r} in {h1}"

    headers = _table_headers(doc)
    for hdr in expected_headers:
        assert hdr in headers, f"{kind.value}: missing table {hdr!r}"

    # Cover title names the stage (R3) and Proprietary notice appears verbatim
    full_xml_text = _extract_docx_text(raw)
    assert DOCUMENT_TITLES[kind] in full_xml_text
    assert PROPRIETARY_NOTICE_TEXT in "\n".join(p.text for p in doc.paragraphs)

    # Every new table caption carries a Word SEQ Table field with pre-filled sequence (R12)
    seq_fields = [
        el.text for el in doc.element.body.iter(qn("w:instrText"))
        if el.text and "SEQ Table" in el.text
    ]
    assert len(seq_fields) >= 1

    # Fabric B starts on a new page when the SAN fabric chapter is present
    fab_b_h2 = [p for p in doc.paragraphs if p.text.strip() == "Fabric B" and (p.style.name or "") == "Heading 2"]
    if fab_b_h2:
        assert fab_b_h2[0].paragraph_format.page_break_before is True


def test_table_01_has_site_and_wwn_and_no_license_row():
    snap = _rack13_snapshot()
    plan = DocumentPlan(kind=DocumentKind.INITIALISATION, title=DOCUMENT_TITLES[DocumentKind.INITIALISATION], chapters=("front_matter", "array_config"))
    raw, _ = render_document(plan, snap)
    doc = _open_docx(raw)
    t01_table = doc.tables[1]
    labels = [r.cells[0].text.strip() for r in t01_table.rows]
    t01 = {r.cells[0].text.strip(): r.cells[1].text.strip() for r in t01_table.rows}
    assert t01["Site"] == "Lab DC-1"
    assert t01["WWN"] == "2FF70002AC02D495"
    assert not any("license" in k.lower() for k in t01)
    assert not any("host ports" in k.lower() for k in t01)
    # Site sits right before Name; WWN sits right after Serial No
    assert labels.index("Site") + 1 == labels.index("Name")
    assert labels.index("WWN") == labels.index("Serial No") + 1
    # HPE green header fill and bordered cells
    shd0 = t01_table.rows[0].cells[0]._tc.find(".//" + qn("w:shd"))
    assert shd0 is not None and shd0.get(qn("w:fill")) == "01A982"


def test_multiswitch_fabric_uses_nscamshow_for_port_map_and_zoning_fabric():
    """Remote array and run-host ports from nscamshow populate port maps and zoning Fabric column."""
    vz_dir = FIXTURES / "vz_fabric"
    sw_a_switchshow = (
        "switchName:\tSW3700B_D24U32_F1\n"
        "switchType:\t191.0\n"
        "switchDomain:\t27\n"
        "switchWwn:\t10:00:38:ba:b0:cc:71:bc\n"
        "zoning:\t\tON (F1_CFG)\n"
        "Index Port Address  Media Speed   State       Proto\n"
        "==================================================\n"
        "   0   0   1b0000   id    N32\t  Online      FC  E-Port  10:00:88:94:71:42:3c:20 \"SWG620_H22U14_F1\" (upstream)\n"
    )
    sw_a_fabricshow = (
        "Switch ID   Worldwide Name          Enet IP Addr    FC IP Addr      Name\n"
        "-------------------------------------------------------------------------\n"
        " 23: fffc17 10:00:00:27:f8:b5:f1:1a 10.64.127.243   0.0.0.0         \"SW6505_D21U36_F1\"\n"
        " 27: fffc1b 10:00:38:ba:b0:cc:71:bc 10.64.122.146   0.0.0.0         \"SW3700B_D24U32_F1\"\n"
        " 83: fffc53 10:00:c4:f5:7c:8b:50:06 10.64.186.6     0.0.0.0         \"SW6600_F23U40_F1\"\n"
    )
    switches = {
        "A": SwitchRead(
            label="A",
            host="10.64.122.146",
            outputs={
                "switchshow": sw_a_switchshow,
                "nsshow": (vz_dir / "F1_nsshow.txt").read_text(encoding="utf-8"),
                "nscamshow": (vz_dir / "F1_nscamshow.txt").read_text(encoding="utf-8"),
                "fabricshow": sw_a_fabricshow,
            },
        ),
        "B": SwitchRead(label="B", read_error="No switch credentials in this run."),
    }
    discovery = DiscoveryReport(
        array_ports=[
            ArrayPort(nsp="0:3:1", node=0, slot=3, card_port=1, wwpn="20310002AC02DEF6", link_state="ready", fabric="odd"),
            ArrayPort(nsp="1:3:1", node=1, slot=3, card_port=1, wwpn="21310002AC02DEF6", link_state="ready", fabric="odd"),
        ],
        hosts=[
            DiscoveredHost(name="ESX1", wwpns=["1000D0BF9CB7A3C9"], in_run=True),
        ],
    )
    showhost = (
        "Id Name Persona      -WWN/iSCSI_Name- Port  IP_addr\n"
        " 1 ESX1 VMware       1000D0BF9CB7A3C9 0:3:1 n/a\n"
        " 1 ESX1 VMware       1000D0BF9CB7A3C9 1:3:1 n/a\n"
    )
    snap = AsBuiltSnapshot(
        serial_no="CZ2D320BT1",
        wwn="2FF70002AC02DEF6",
        showhost_d=showhost,
        switches=switches,
        discovery=discovery,
    )

    fview = build_fabric_view(snap)
    fab_a = next(b for b in fview.fabrics if b.label == "A")
    by_wwpn = {r.connected_wwpn.replace(":", "").upper(): r for r in fab_a.port_map}

    # Local E-port + remote D22U27 array ports (0:3:1, 1:3:1) + remote NPIV Initiator host (ESX1)
    assert set(by_wwpn) == {
        "1000889471423C20",
        "20310002AC02DEF6",
        "21310002AC02DEF6",
        "1000D0BF9CB7A3C9",
    }
    assert by_wwpn["20310002AC02DEF6"].port == "SW6505_D21U36_F1 port 12"
    assert by_wwpn["20310002AC02DEF6"].identified_as == "CZ2D320BT1 port 0:3:1"
    assert by_wwpn["21310002AC02DEF6"].port == "SW6505_D21U36_F1 port 13"
    assert by_wwpn["1000D0BF9CB7A3C9"].port == "SW6600_F23U40_F1 port 27"
    assert by_wwpn["1000D0BF9CB7A3C9"].speed == "8G"
    assert by_wwpn["1000D0BF9CB7A3C9"].identified_as == "ESX1"
    # Array ports sentence includes Fabric A remote array ports
    assert "0:3:1 and 1:3:1 on Fabric A" in fview.array_ports_sentence

    # Zoning chapter resolves Fabric A array ports and ESX1's Fabric column to "A"
    zview = build_zoning_view(snap)
    fab_a_ports = next(f for f in zview.array_ports_by_fabric if f.label == "A")
    assert fab_a_ports.ports == ("0:3:1", "1:3:1")
    esx_row = next(r for r in zview.host_rows if r.server == "ESX1")
    assert esx_row.fabric == "A"

    # Naming reference prefers a host with active array logins over an unlogged host listed earlier
    mixed_showhost = (
        "Id Name     Persona       -WWN/iSCSI_Name- Port  IP_addr\n"
        " 1 AAA_OFF  VMware        1000D0BF9CB7A3C9 ---   n/a\n"
        " 2 ESX1     VMware        100070106FE9A979 0:3:1 n/a\n"
    )
    snap_mixed = snap.model_copy(update={"showhost_d": mixed_showhost})
    zview_mixed = build_zoning_view(snap_mixed)
    assert zview_mixed.host_alias_example == "ESX1_hba1"
    assert zview_mixed.zone_example.startswith("ESX1_hba1_CZ2D320BT1_")

    # A host present in a switch's nscamshow on one fabric with NO array ports seen must NOT
    # emit a contradictory "logs in to the array on Fabric X only." observation.
    unlogged_showhost = (
        "Id Name     Persona       -WWN/iSCSI_Name- Port IP_addr\n"
        " 1 ESX1     VMware        1000D0BF9CB7A3C9 ---  n/a\n"
    )
    snap_both_sw = snap.model_copy(
        update={
            "showhost_d": unlogged_showhost,
            "switches": {
                "A": switches["A"],
                "B": SwitchRead(label="B", host="10.64.127.244", outputs={}),
            },
        },
    )
    zview_unlogged = build_zoning_view(snap_both_sw)
    unlogged_row = next(r for r in zview_unlogged.host_rows if r.server == "ESX1")
    assert unlogged_row.fabric == "A" and unlogged_row.ports_seen == ()
    assert not any("logs in to the array on Fabric" in o for o in zview_unlogged.observations)
    assert any("ESX1 has no FC login on the array." in o for o in zview_unlogged.observations)


# ------------------------------------------------------------------ rack13 oracle tests

def test_fabric_oracle_rack13_port_map_filters_foreign_and_npiv_shadows():
    discovery = DiscoveryReport(
        hosts=[
            DiscoveredHost(
                name="esxi-rack13-u25",
                wwpns=["10005CED8C5312A8", "10005CED8C5312A9"],
                in_run=True,
                serial_number="MXQ1234567",
            ),
        ],
    )
    snap = _rack13_snapshot(discovery=discovery)
    view = build_fabric_view(snap)
    by_label = {b.label: b for b in view.fabrics}

    # Fabric A: array ports 0:3:4 and 1:3:3 + run host 10005CED8C5312A9; foreign 51402EC02089CC1E & 10005CED8C5312A3 excluded
    fab_a = by_label["A"]
    assert fab_a.switch is not None
    assert fab_a.switch.switch_name == "SAN6700R13U38"
    assert fab_a.switch.switch_wwn == "10:00:38:ba:b0:9c:d2:20"
    assert fab_a.switch.model == "Switch type 181.0"
    assert fab_a.switch.effective_cfg == "rack13_F1_cfg"
    a_wwpns = {r.connected_wwpn.replace(":", "").upper() for r in fab_a.port_map}
    assert all(":" in r.connected_wwpn for r in fab_a.port_map)
    assert a_wwpns == {"20340002AC02D495", "21330002AC02D495", "10005CED8C5312A9"}
    assert "51402EC02089CC1E" not in a_wwpns
    assert "10005CED8C5312A3" not in a_wwpns

    # NPIV shadow WWPNs from F1_nsshow_2026-12-01.txt must produce no port-map row
    f1_ns = parse_nameserver(snap.switches["A"].outputs["nsshow"])
    npiv_wwpns = {d.wwpn.upper() for d in f1_ns.values() if d.is_npiv}
    assert npiv_wwpns, "fixture must contain NPIV shadows"
    assert not (a_wwpns & npiv_wwpns)

    # Fabric B: array ports 0:3:3 and 1:3:4 + run host 10005CED8C5312A8 only (M1);
    # non-run array host objects (10005CED8C531294) and foreign hosts (51402EC02089CC1C, 10005CED8C5312A2) excluded
    fab_b = by_label["B"]
    b_wwpns = {r.connected_wwpn.replace(":", "").upper() for r in fab_b.port_map}
    assert b_wwpns == {"20330002AC02D495", "21340002AC02D495", "10005CED8C5312A8"}
    assert "10005CED8C531294" not in b_wwpns
    assert "51402EC02089CC1C" not in b_wwpns
    assert "10005CED8C5312A2" not in b_wwpns

    # Array ports sentence names all 4 ports across both fabrics
    assert "0:3:4" in view.array_ports_sentence and "1:3:3" in view.array_ports_sentence
    assert "0:3:3" in view.array_ports_sentence and "1:3:4" in view.array_ports_sentence


def test_fabric_oracle_eport_from_older_f1_switchshow():
    older_f1 = (RACK13_FABRIC / "F1_switchshow.txt").read_text(encoding="utf-8")
    switches = {
        "A": SwitchRead(label="A", host="10.132.30.38", outputs={"switchshow": older_f1}),
    }
    snap = _rack13_snapshot(switches=switches)
    view = build_fabric_view(snap)
    fab_a = next(b for b in view.fabrics if b.label == "A")
    eport_rows = [r for r in fab_a.port_map if "SN6000B-SANB-ZR07U40" in r.identified_as]
    assert len(eport_rows) == 1
    assert eport_rows[0].port == "19"
    assert "10:00:88:94:71:af:36:a0" in eport_rows[0].connected_wwpn.lower()


def test_zoning_oracle_excludes_unknown_unclaimed_and_includes_run_host_unclaimed():
    # In rack13 showhost_d.txt, 10005CBA2CFF6BD0 is an unclaimed (--) login.
    # Mark a different unclaimed WWPN (or 10005CBA2CFF6BD0) as a run host and verify the other unclaimed ones are excluded.
    discovery = DiscoveryReport(
        hosts=[
            DiscoveredHost(
                name="esxi-unclaimed-run-host",
                wwpns=["10005CBA2CFF6BD0"],
                in_run=True,
                serial_number="MXQ9999999",
            ),
            DiscoveredHost(
                name="esxi-no-login-host",
                wwpns=["1000000000000001"],
                in_run=True,
            ),
        ],
        host_hbas=[
            HostHba(host_name="10.132.30.136", wwpn="10005CED8C5312A8", model="HPE SN1610Q 32Gb FC"),
        ],
    )
    snap = _rack13_snapshot(discovery=discovery)
    view = build_zoning_view(snap)
    by_wwpn = {r.wwpn.replace(":", "").upper(): r for r in view.host_rows}

    # Host object WWPN gets HBA model and fabric
    assert by_wwpn["10005CED8C5312A8"].server == "10.132.30.136"
    assert by_wwpn["10005CED8C5312A8"].hba == "HPE SN1610Q 32Gb FC"
    assert by_wwpn["10005CED8C5312A8"].fabric == "B"
    assert by_wwpn["10005CED8C5312A9"].fabric == "A"

    # Unclaimed login belonging to run host is included and named from discovery
    assert by_wwpn["10005CBA2CFF6BD0"].server == "esxi-unclaimed-run-host"

    # Unknown unclaimed logins (e.g. 51402EC02089CC1C in showhost_d.txt) are excluded
    assert "51402EC02089CC1C" not in by_wwpn

    # Observation detects run host with no login
    assert any("esxi-no-login-host" in obs for obs in view.observations)


def test_provisioning_view_carries_host_serial_from_discovery():
    discovery = DiscoveryReport(
        hosts=[DiscoveredHost(name="10.132.30.136", wwpns=["10005CED8C5312A8"], in_run=True, serial_number="SGH-HOST-01")],
    )
    snap = _rack13_snapshot(discovery=discovery)
    view = build_provisioning_view(snap)
    row = next(h for h in view.hosts if h.host_name == "10.132.30.136")
    assert row.serial_number == "SGH-HOST-01"
    assert row.rack == "" and row.u_location == ""


# ------------------------------------------------------------------ determinism + missing switch creds

def test_render_document_is_deterministic_byte_identical_document_xml():
    snap = _rack13_snapshot()
    plan = DocumentPlan(
        kind=DocumentKind.DISCOVERY_ZONING_PROVISIONING,
        title=DOCUMENT_TITLES[DocumentKind.DISCOVERY_ZONING_PROVISIONING],
        chapters=CHAPTER_ORDER,
    )
    bytes1, _ = render_document(plan, snap)
    bytes2, _ = render_document(plan, snap)
    xml1 = zipfile.ZipFile(io.BytesIO(bytes1)).read("word/document.xml")
    xml2 = zipfile.ZipFile(io.BytesIO(bytes2)).read("word/document.xml")
    assert xml1 == xml2


def test_missing_switch_creds_renders_not_collected_and_warns():
    snap = _rack13_snapshot(
        switches={
            "A": SwitchRead(label="A", read_error="No switch credentials in this run."),
            "B": SwitchRead(label="B", read_error="No switch credentials in this run."),
        },
    )
    plan = DocumentPlan(
        kind=DocumentKind.DISCOVERY_ZONING_PROVISIONING,
        title=DOCUMENT_TITLES[DocumentKind.DISCOVERY_ZONING_PROVISIONING],
        chapters=("front_matter", "fabric"),
    )
    raw, warnings = render_document(plan, snap)
    doc = _open_docx(raw)
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "Not collected in this run." in text
    assert any("Fabric A" in w and "No switch credentials" in w for w in warnings)
    assert any("Fabric B" in w and "No switch credentials" in w for w in warnings)


# ------------------------------------------------------------------ R14 customer-string SHA-256 guard

def _tokens_from_text(text: str) -> set[str]:
    lower = text.lower()
    # Match both hyphenated tokens and bare alphanumeric tokens
    tokens = set(re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", lower))
    tokens.update(re.findall(r"[a-z0-9]+", lower))
    return tokens


def _extract_docx_text(raw: bytes) -> str:
    parts: list[str] = []
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        for name in zf.namelist():
            if name.endswith(".xml"):
                xml_bytes = zf.read(name)
                try:
                    root = ET.fromstring(xml_bytes)
                    parts.append(" ".join(t for t in root.itertext() if t))
                except ET.ParseError:
                    parts.append(xml_bytes.decode("utf-8", errors="ignore"))
    return "\n".join(parts)


def _assert_no_forbidden_tokens(source: str, text: str) -> None:
    for tok in _tokens_from_text(text):
        digest = hashlib.sha256(tok.encode("utf-8")).hexdigest()
        assert digest not in _FORBIDDEN_TOKEN_HASHES, f"Forbidden customer/site token found in {source} (sha256={digest[:12]})"


def test_r14_resources_contain_no_forbidden_customer_strings():
    for path in sorted(RESOURCES.rglob("*")):
        if not path.is_file():
            continue
        raw = path.read_bytes()
        if path.suffix.lower() in (".docx", ".dotx"):
            _assert_no_forbidden_tokens(str(path.relative_to(RESOURCES)), _extract_docx_text(raw))
        elif b"\x00" not in raw:
            _assert_no_forbidden_tokens(str(path.relative_to(RESOURCES)), raw.decode("utf-8", errors="ignore"))


def test_r14_rendered_documents_contain_no_forbidden_customer_strings():
    snap = _rack13_snapshot(
        mode=RunMode.CUSTOM,
        selected_steps=["greenlake", "discover", "ports", "zoning", "provision", "replicate", "failover_test", "verify", "asbuilt"],
    )
    for plan in documents_for(snap.mode, snap.selected_steps):
        raw, _ = render_document(plan, snap)
        _assert_no_forbidden_tokens(f"rendered:{plan.kind.value}", _extract_docx_text(raw))


def test_r14_app_text_files_contain_no_forbidden_customer_strings():
    app_root = Path(__file__).resolve().parents[2]
    self_path = Path(__file__).resolve()
    res = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=app_root,
        capture_output=True,
        text=True,
        check=True,
    )
    for rel in res.stdout.splitlines():
        path = (app_root / rel).resolve()
        if not path.is_file() or path == self_path:
            continue
        raw = path.read_bytes()
        if b"\x00" in raw:
            continue
        _assert_no_forbidden_tokens(rel, raw.decode("utf-8", errors="ignore"))


# ------------------------------------------------------------------ Review round 1 regressions (H1-H3, L1, M3-M4, O1-O3)

def test_h1_rack13_all_activities_have_no_placeholder_warning():
    snap = _rack13_snapshot(
        mode=RunMode.CUSTOM,
        selected_steps=["greenlake", "discover", "ports", "zoning", "provision", "replicate", "failover_test", "verify", "asbuilt"],
        discovery=DiscoveryReport(
            hosts=[DiscoveredHost(name="esxi-rack13-u25", wwpns=["10005CED8C5312A8", "10005CED8C5312A9"], in_run=True)],
        ),
    )
    for plan in documents_for(snap.mode, snap.selected_steps):
        _raw, warnings = render_document(plan, snap)
        assert not any("Placeholders are still unfilled" in w for w in warnings), f"{plan.kind}: {warnings}"


def test_h2_zoning_observations_respect_unread_switch_isl_and_failed_showhost():
    # 1. One switch unread: no one-fabric observation emitted (prove assertion can fail when both read)
    single_fab_showhost = (
        "Id Name   Persona       -WWN/iSCSI_Name- Port  IP_addr\n"
        " 1 esxi-1 Generic-ALUA  10005CED8C5312A9 0:3:4 n/a\n"
        " 1 esxi-1 Generic-ALUA  10005CED8C5312A9 1:3:3 n/a\n"
    )
    disc_one = DiscoveryReport(hosts=[DiscoveredHost(name="esxi-1", wwpns=["10005CED8C5312A9"], in_run=True)])
    snap_both = _rack13_snapshot(discovery=disc_one).model_copy(update={"showhost_d": single_fab_showhost})
    view_both = build_zoning_view(snap_both)
    assert any(re.search(r"logs in to the array on Fabric . only", obs) for obs in view_both.observations)

    switches_one = {
        "A": _rack13_switch_reads()["A"],
        "B": SwitchRead(label="B", read_error="No switch credentials in this run."),
    }
    snap_one = _rack13_snapshot(switches=switches_one, discovery=disc_one).model_copy(
        update={"showhost_d": single_fab_showhost},
    )
    view_one = build_zoning_view(snap_one)
    assert not any(re.search(r"logs in to the array on Fabric . only", obs) for obs in view_one.observations)

    # 2. Host behind ISL: WWPN absent from local nsshow, but sees array port 0:3:4 (Fabric A) -> resolved to A
    isl_showhost = (
        "Id Name     Persona       -WWN/iSCSI_Name- Port  IP_addr\n"
        " 1 isl-host Generic-ALUA  100000000000ABCD 0:3:4 n/a\n"
        " 1 isl-host Generic-ALUA  100000000000ABCD 1:3:3 n/a\n"
    )
    snap_isl = _rack13_snapshot(discovery=DiscoveryReport()).model_copy(update={"showhost_d": isl_showhost})
    view_isl = build_zoning_view(snap_isl)
    row = next(r for r in view_isl.host_rows if r.server == "isl-host")
    assert row.fabric == "A"

    # 3. showhost -d failed / absent: zero observations, Not collected note + warning
    snap_err = _rack13_snapshot(discovery=DiscoveryReport()).model_copy(
        update={"showhost_d": "", "read_errors": {"showhost -d": "ArrayCliError: timed out"}},
    )
    view_err = build_zoning_view(snap_err)
    assert view_err.showhost_not_collected_reason == "ArrayCliError: timed out"
    assert view_err.observations == ()
    plan = DocumentPlan(kind=DocumentKind.DISCOVERY_ZONING_PROVISIONING, title=DOCUMENT_TITLES[DocumentKind.DISCOVERY_ZONING_PROVISIONING], chapters=("front_matter", "zoning"))
    raw, warnings = render_document(plan, snap_err)
    text = "\n".join(p.text for p in _open_docx(raw).paragraphs)
    assert "Not collected in this run." in text
    assert "ArrayCliError: timed out" in text
    assert any("ArrayCliError: timed out" in w for w in warnings)


def test_h3_array_ports_prefer_switch_over_discovery_parity_and_label_fallback():
    # Discovery claims standard parity (0:3:3 odd/A, 0:3:4 even/B) while rack13 switches show cross-parity
    # (F1/A has 0:3:4, 1:3:3; F2/B has 0:3:3, 1:3:4).
    parity_disc = DiscoveryReport(
        array_ports=[
            ArrayPort(nsp="0:3:3", node=0, slot=3, card_port=3, link_state="ready", fabric="odd"),
            ArrayPort(nsp="1:3:3", node=1, slot=3, card_port=3, link_state="ready", fabric="odd"),
            ArrayPort(nsp="0:3:4", node=0, slot=3, card_port=4, link_state="ready", fabric="even"),
            ArrayPort(nsp="1:3:4", node=1, slot=3, card_port=4, link_state="ready", fabric="even"),
        ],
    )
    # Both switches read: switch truth wins
    snap_both = _rack13_snapshot(discovery=parity_disc)
    fview = build_fabric_view(snap_both)
    assert "0:3:4 and 1:3:3 on Fabric A" in fview.array_ports_sentence
    assert "0:3:3 and 1:3:4 on Fabric B" in fview.array_ports_sentence
    assert "from discovery" not in fview.array_ports_sentence

    # Fabric B unread: Fabric A uses switch truth, Fabric B falls back to discovery parity and says so
    snap_half = _rack13_snapshot(
        discovery=parity_disc,
        switches={"A": _rack13_switch_reads()["A"], "B": SwitchRead(label="B", read_error="unreachable")},
    )
    fview_half = build_fabric_view(snap_half)
    assert "0:3:4 and 1:3:3 on Fabric A" in fview_half.array_ports_sentence
    assert "from discovery; switch not read" in fview_half.array_ports_sentence
    zview_half = build_zoning_view(snap_half)
    fab_b_ports = next(f for f in zview_half.array_ports_by_fabric if f.label == "B")
    assert fab_b_ports.from_discovery is True


def test_l1_zoning_naming_example_uses_same_fabric_or_omits():
    snap = _rack13_snapshot(discovery=DiscoveryReport())
    zview = build_zoning_view(snap)
    assert zview.host_alias_example != ""
    # Empty snapshot has no host/array port on same fabric -> example omitted, no invented names
    empty_zview = build_zoning_view(AsBuiltSnapshot(serial_no="CZ2D2K014S", discovery=DiscoveryReport()))
    assert empty_zview.host_alias_example == ""
    assert "server01" not in empty_zview.zone_example


def test_m3_absent_sources_render_not_collected_and_warn():
    snap = AsBuiltSnapshot(
        mode=RunMode.BOTH,
        customer="Example Corp",
        site="Lab DC-1",
        application_workload="vSphere",
        purpose="block",
        serial_no="CZ2D2K014S",
        showhost_d=(RACK13_ARRAY / "showhost_d.txt").read_text(encoding="utf-8"),
        switches=_rack13_switch_reads(),
    )
    plan = DocumentPlan(
        kind=DocumentKind.DISCOVERY_ZONING_PROVISIONING,
        title=DOCUMENT_TITLES[DocumentKind.DISCOVERY_ZONING_PROVISIONING],
        chapters=("front_matter", "zoning", "provisioning", "snapshots"),
    )
    raw, warnings = render_document(plan, snap)
    text = "\n".join(p.text for p in _open_docx(raw).paragraphs)
    assert "Not collected in this run." in text
    assert any("unclaimed logins" in w.lower() for w in warnings)
    assert any("host serial numbers" in w.lower() for w in warnings)
    assert any("Snapshot data was not collected" in w for w in warnings)

    rep_plan = DocumentPlan(
        kind=DocumentKind.REPLICATION,
        title=DOCUMENT_TITLES[DocumentKind.REPLICATION],
        chapters=("front_matter", "replication"),
    )
    _rep_raw, rep_warnings = render_document(rep_plan, snap)
    assert any("Replication live data was not collected" in w for w in rep_warnings)


def test_m4_table_captions_are_sequential_unique_and_table01_is_seq_field():
    snap = _rack13_snapshot(
        mode=RunMode.BOTH,
        discovery=DiscoveryReport(
            hosts=[DiscoveredHost(name="esxi-rack13-u25", wwpns=["10005CED8C5312A8", "10005CED8C5312A9"], in_run=True)],
        ),
    )
    for plan in documents_for(snap.mode, snap.selected_steps):
        raw, _ = render_document(plan, snap)
        doc = _open_docx(raw)
        seq_nums: list[int] = []
        for p in doc.element.body.iter(qn("w:p")):
            in_seq, after_sep = False, False
            for r in p.findall(qn("w:r")):
                instr = r.find(qn("w:instrText"))
                if instr is not None and "SEQ Table" in (instr.text or ""):
                    in_seq = True
                    continue
                fc = r.find(qn("w:fldChar"))
                if fc is not None and in_seq:
                    ftype = fc.get(qn("w:fldCharType"))
                    if ftype == "separate":
                        after_sep = True
                    elif ftype == "end":
                        in_seq = after_sep = False
                    continue
                if in_seq and after_sep:
                    t = r.find(qn("w:t"))
                    if t is not None and t.text:
                        seq_nums.append(int(t.text.strip()))
                        after_sep = False
        assert seq_nums == list(range(1, len(seq_nums) + 1)), f"{plan.kind}: {seq_nums}"
        # No legacy hardcoded "Table 01 :" survives
        all_paras = "\n".join(p.text for p in doc.paragraphs)
        assert "Table 01 :" not in all_paras


def test_o1_rendered_package_defines_toggle_designation_custom_property(tmp_path):
    """Non-R4 custom templates still get ToggleDesignation defined so legacy footers never error."""
    legacy = tmp_path / "legacy.docx"
    docx.Document().save(str(legacy))
    snap = _rack13_snapshot()
    raw, _ = render_document(documents_for(RunMode.FULL_ONBOARDING, [])[0], snap, template=legacy)
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        assert "docProps/custom.xml" in zf.namelist()
        custom_xml = zf.read("docProps/custom.xml").decode("utf-8")
        assert 'name="ToggleDesignation"' in custom_xml
        assert "<vt:lpwstr>  </vt:lpwstr>" in custom_xml


def test_o1_existing_custom_xml_preserves_properties_and_appends_next_pid(tmp_path):
    from alletra_onboard.application.documents.compose import (
        _CUSTOM_PROPS_CT,
        _CUSTOM_PROPS_REL,
    )

    tpl_src = tmp_path / "base_legacy.docx"
    docx.Document().save(str(tpl_src))
    existing_custom = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties" '
        b'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
        b'<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2" name="ProjectCode">'
        b'<vt:lpwstr>LAB-13</vt:lpwstr></property></Properties>'
    )
    tpl = tmp_path / "custom_tpl.docx"
    with zipfile.ZipFile(tpl_src, "r") as zin, zipfile.ZipFile(tpl, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "[Content_Types].xml":
                override = f'<Override PartName="/docProps/custom.xml" ContentType="{_CUSTOM_PROPS_CT}"/>'
                data = data.replace(b"</Types>", override.encode() + b"</Types>")
            elif item.filename == "_rels/.rels":
                rel = f'<Relationship Id="rIdCustomProps" Type="{_CUSTOM_PROPS_REL}" Target="docProps/custom.xml"/>'
                data = data.replace(b"</Relationships>", rel.encode() + b"</Relationships>")
            zout.writestr(item, data)
        zout.writestr("docProps/custom.xml", existing_custom)

    snap = _rack13_snapshot()
    raw, _ = render_document(documents_for(RunMode.FULL_ONBOARDING, [])[0], snap, template=tpl)
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        custom_xml = zf.read("docProps/custom.xml").decode("utf-8")
        assert 'name="ProjectCode"' in custom_xml
        assert "LAB-13" in custom_xml
        assert 'pid="3"' in custom_xml
        assert 'name="ToggleDesignation"' in custom_xml


def test_full_onboarding_and_verify_only_have_zero_warnings_without_discovery():
    for mode in (RunMode.FULL_ONBOARDING, RunMode.VERIFY_ONLY):
        snap = _rack13_snapshot(mode=mode, discovery=None)
        full_plan = documents_for(mode, [])[-1]
        raw, warnings = render_document(full_plan, snap)
        assert warnings == [], f"{mode}: {warnings}"
        text = "\n".join(p.text for p in _open_docx(raw).paragraphs)
        assert "Discovery was not run" not in text


def test_o2_snapshot_and_switch_read_forbid_extra_fields():
    with pytest.raises(ValidationError):
        AsBuiltSnapshot.model_validate({"serial_no": "S1", "ip": "10.0.0.1"})
    with pytest.raises(ValidationError):
        SwitchRead.model_validate({"label": "A", "bogus": 1})
