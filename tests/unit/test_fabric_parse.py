"""SPEC-032 R6 / R8: pure Brocade FOS parsers and BrocadeClient read-only allowlist."""

from __future__ import annotations

from pathlib import Path

import pytest

from alletra_onboard.adapters.fabric.brocade_client import ALLOWED_READ, BrocadeClient
from alletra_onboard.domain import fabric_parse as fp
from alletra_onboard.domain.errors import BrocadeError
from alletra_onboard.domain.zoning import NsDevice

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "rack13_fabric"


def _fx(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# ------------------------------------------------------------------ switchshow

def test_parse_switchshow_pins_dated_fos_9_2_captures():
    f1 = fp.parse_switchshow(_fx("F1_switchshow_2026-12-01.txt"))
    assert f1.name == "SAN6700R13U38"
    assert f1.switch_type == "181.0"
    assert f1.domain == 1
    assert f1.wwn == "100038BAB09CD220"
    assert f1.effective_cfg == "rack13_F1_cfg"
    assert f1.fabric_name == "Training_Lab_Rack12"
    assert len(f1.ports) == 64

    by_idx = {p.index: p for p in f1.ports}
    # NPIV port: N Port + 1 NPIV public
    assert by_idx[0].address == "010000" and by_idx[0].state == "Online"
    assert by_idx[0].port_type == "F-Port" and by_idx[0].is_npiv is True and by_idx[0].connected_wwpn == ""
    # Single-login F-Port with trailing WWPN
    assert by_idx[3].port_type == "F-Port" and by_idx[3].is_npiv is False
    assert by_idx[3].connected_wwpn == "10005CED8C5312A9"
    # POD-unlicensed port: parenthesised note "(Ports on Demand license not assigned or reserved yet)" ignored
    assert by_idx[4].state == "No_Light" and by_idx[4].port_type == "" and by_idx[4].connected_wwpn == ""

    f2 = fp.parse_switchshow(_fx("F2_switchshow_2026-12-01.txt"))
    assert (f2.name, f2.domain, f2.wwn, f2.effective_cfg, f2.fabric_name) == (
        "SAN6700R13U40", 2, "100038BAB0990960", "cfg1", "Training_Lab_Rack11",
    )
    assert len(f2.ports) == 64


def test_parse_switchshow_parses_e_port_remote_wwn_and_name():
    sw = fp.parse_switchshow(_fx("F1_switchshow.txt"))
    eports = [p for p in sw.ports if p.port_type == "E-Port"]
    assert len(eports) == 1
    ep = eports[0]
    assert (ep.index, ep.port, ep.address, ep.speed, ep.state, ep.proto) == (
        19, 19, "011300", "N16", "Online", "FC",
    )
    assert ep.remote_wwn == "1000889471AF36A0"
    assert ep.remote_name == "SN6000B-SANB-ZR07U40"


# ------------------------------------------------------------------ chassisshow / firmwareshow / fabricshow

def test_parse_chassisshow_reads_only_chassis_wwn_unit_and_ignores_psu_serials():
    f1 = fp.parse_chassisshow(_fx("F1_chassisshow_2026-12-01.txt"))
    assert f1 == fp.ChassisInfo(serial_num="CZC50825RA", factory_serial_num="FME1908W04A")
    # Power supply factory serials in F1_chassisshow must NOT overwrite the chassis serial
    assert f1.factory_serial_num not in ("2047S02364", "2047S02365")

    f2 = fp.parse_chassisshow(_fx("F2_chassisshow_2026-12-01.txt"))
    assert f2 == fp.ChassisInfo(serial_num="CZC50825RG", factory_serial_num="FME1908W04G")


def test_parse_firmwareshow_extracts_fos_version():
    assert fp.parse_firmwareshow(_fx("F1_firmwareshow_2026-12-01.txt")) == "v9.2.0b1"
    assert fp.parse_firmwareshow(_fx("F2_firmwareshow_2026-12-01.txt")) == "v9.2.0b1"
    assert fp.parse_firmwareshow("") == ""


def test_parse_fabricshow_extracts_per_domain_ip_and_name():
    f1 = fp.parse_fabricshow(_fx("F1_fabricshow_2026-12-01.txt"))
    assert f1.fabric_name == "Training_Lab_Rack12"
    assert f1.switches == (
        fp.FabricSwitch(domain=1, wwn="100038BAB09CD220", enet_ip="10.132.30.111", name="SAN6700R13U38", principal=True),
    )

    f2 = fp.parse_fabricshow(_fx("F2_fabricshow_2026-12-01.txt"))
    assert f2.fabric_name == "Training_Lab_Rack11"
    assert f2.switches == (
        fp.FabricSwitch(domain=2, wwn="100038BAB0990960", enet_ip="10.132.30.112", name="SAN6700R13U40", principal=True),
    )


# ------------------------------------------------------------------ nsshow + port-map join

def test_parse_nameserver_detects_array_npiv_fc_nvme_shadows():
    ns1 = fp.parse_nameserver(_fx("F1_nsshow_2026-12-01.txt"))
    assert len(ns1) == 7
    npiv = [d for d in ns1.values() if d.is_npiv]
    phys = [d for d in ns1.values() if not d.is_npiv]
    assert len(npiv) == 2 and len(phys) == 5
    # Physical array port at 010000 has shadow at 010001 whose permanent_wwpn points to it
    phys_0 = ns1["20340002AC02D495"]
    assert phys_0.pid == "010000" and phys_0.node_wwn == "2FF70002AC02D495" and not phys_0.is_npiv
    shadow_0 = next(d for d in npiv if d.pid == "010001")
    assert shadow_0.permanent_wwpn == "20340002AC02D495" and shadow_0.is_npiv

    ns2 = fp.parse_nameserver(_fx("F2_nsshow_2026-12-01.txt"))
    assert len(ns2) == 8
    assert sum(d.is_npiv for d in ns2.values()) == 2
    assert sum(not d.is_npiv for d in ns2.values()) == 6


def test_join_switch_ports_skips_npiv_shadows_and_joins_on_address_prefix_not_index():
    sw1 = fp.parse_switchshow(_fx("F1_switchshow_2026-12-01.txt"))
    ns1 = fp.parse_nameserver(_fx("F1_nsshow_2026-12-01.txt"))
    rows = fp.join_switch_ports(sw1, ns1)
    assert len(rows) == 5
    assert all(r.device is not None and not r.device.is_npiv for r in rows)
    assert [r.port.address for r in rows] == ["010000", "010100", "010300", "010900", "010b00"]

    # Non-identity area test: port index 4 has address 012a00 (area 0x2a != 4)
    port = fp.SwitchPort(index=4, port=4, address="012a00", media="id", speed="N32", state="Online",
                         proto="FC", port_type="F-Port")
    eport = fp.SwitchPort(index=19, port=19, address="011300", media="id", speed="N16", state="Online",
                          proto="FC", port_type="E-Port", remote_wwn="1000889471AF36A0", remote_name="PEER-SW")
    sw = fp.SwitchInfo(ports=(port, eport))
    phys = NsDevice(wwpn="2000000000000001", pid="012a00", device_type="Target")
    shadow = NsDevice(wwpn="2000000000000002", pid="012a01", device_type="NPIV Target",
                      permanent_wwpn="2000000000000001")
    joined = fp.join_switch_ports(sw, {phys.wwpn: phys, shadow.wwpn: shadow})
    assert len(joined) == 2
    assert joined[0].port.index == 4 and joined[0].device == phys
    assert joined[1].port.index == 19 and joined[1].device is None


def test_parse_nscam_ports_parses_remote_array_and_npiv_initiator_but_skips_target_shadows():
    vz_dir = FIXTURES.parent / "vz_fabric"
    nscam_text = (vz_dir / "F1_nscamshow.txt").read_text(encoding="utf-8")
    fab = fp.FabricShowInfo(
        switches=(
            fp.FabricSwitch(domain=23, wwn="10000027F8B5F11A", enet_ip="10.64.127.243", name="SW6505_D21U36_F1"),
            fp.FabricSwitch(domain=83, wwn="1000C4F57C8B5006", enet_ip="10.64.186.6", name="SW6600_F23U40_F1"),
        ),
    )
    entries = fp.parse_nscam_ports(nscam_text, fab)
    by_wwpn = {e.device.wwpn: e for e in entries}

    # Physical D22U27 array ports on Domain 23 (FOS 7.0.2c, no speed line)
    p031 = by_wwpn["20310002AC02DEF6"]
    assert (p031.domain, p031.switch_name, p031.port, p031.device.array_nsp) == (23, "SW6505_D21U36_F1", "12", "0:3:1")
    p131 = by_wwpn["21310002AC02DEF6"]
    assert (p131.domain, p131.switch_name, p131.port, p131.device.array_nsp) == (23, "SW6505_D21U36_F1", "13", "1:3:1")

    # FOS 7.x NPIV array shadows ("NPIV Unknown(initiator/target)") must be excluded
    assert "20310102ADF2DEF6" not in by_wwpn
    assert "21310102ADF2DEF6" not in by_wwpn

    # Real Blade/VC NPIV Initiator host (ESX1 on Domain 83, port 27, 8G) must be kept
    esx1 = by_wwpn["1000D0BF9CB7A3C9"]
    assert (esx1.domain, esx1.switch_name, esx1.port, esx1.speed) == (83, "SW6600_F23U40_F1", "27", "8G")
    assert esx1.device.is_npiv_initiator and not esx1.device.is_npiv_shadow


def test_parse_fabric_nameserver_prefers_local_nsshow_without_cross_output_bleed():
    local = (
        " N    1b0200;      3;20:34:00:02:ac:02:de:f6;2f:f7:00:02:ac:02:de:f6; na\n"
        '    PortSymb: [31] "CZ2D320BT1 - 0:3:4 - HPE64004-B"\n'
        "    Port Index: 2\n"
    )
    remote = (
        "    Device link speed: 8G\n"  # stray pre-entry line in remote output must not attach to local
        " N    170c00;      3;20:34:00:02:ac:02:de:f6;2f:f7:00:02:ac:02:de:f6; na\n"
        "    Port Index: 99\n"
    )
    combined = fp.parse_fabric_nameserver(local, remote)
    dev = combined["20340002AC02DEF6"]
    assert dev.pid == "1b0200"
    assert dev.port_index == 2
    assert dev.link_speed == ""


# ------------------------------------------------------------------ BrocadeClient read-only allowlist

@pytest.mark.parametrize("cmd", ["chassisshow", "firmwareshow"])
def test_brocade_client_allows_bare_chassisshow_and_firmwareshow(cmd):
    assert cmd in ALLOWED_READ
    client = BrocadeClient("10.0.0.1", "admin", "pw")
    client._guard(cmd)  # must not raise


@pytest.mark.parametrize("bad", [
    "chassisshow -f",
    "chassisshow --all",
    "firmwareshow -v",
    "chassisshow; reboot",
    "firmwareshow | cat",
    "firmwaredownload",
    "cfgdisable",
])
def test_brocade_client_refuses_options_arguments_and_writes(bad):
    client = BrocadeClient("10.0.0.1", "admin", "pw")
    with pytest.raises(BrocadeError):
        client._guard(bad)
