"""Unit and API tests for opt-in iSCSI VLAN direct apply (ADR 0017 amended 2026-11-17, SPEC-024 R4/R5)."""

from __future__ import annotations

import io
import time
from pathlib import Path
from typing import Any

import docx
import pytest
from docx.oxml.ns import qn
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pydantic import SecretStr

from alletra_onboard.adapters.persistence.sqlite import SqliteRunStore
from alletra_onboard.api.app import create_app
from alletra_onboard.application.documents.snapshot import AsBuiltSnapshot
from alletra_onboard.application.platform import init_sheet
from alletra_onboard.application.provisioning import iscsi_network, iscsi_vlan_apply
from alletra_onboard.application.provisioning.iscsi_vlan_apply import (
    IscsiVlanInputs,
    apply_iscsi_vlans,
    plan_objects_for,
)
from alletra_onboard.application.runs.apply_record import APPLY_RECORD_ARTIFACT
from alletra_onboard.application.runs.event_bus import InMemoryEventBus
from alletra_onboard.application.service import OnboardingService
from alletra_onboard.config import Settings
from alletra_onboard.domain.approval import Approval
from alletra_onboard.domain.errors import ApplyRecordError, ArrayCliError
from alletra_onboard.domain.models import RunMode, RunStatus
from alletra_onboard.domain.network import (
    IscsiVlanApplyResult,
    IscsiVlanInterface,
    IscsiVlanRequest,
    PortNetworkView,
)
from alletra_onboard.domain.plan_objects import IscsiVlanTarget, PortPlanObjects
from alletra_onboard.domain.shared import EndpointCreds

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "iscsi_vlan"
RACK13 = FIX / "rack13"
TAGGED = FIX / "tagged"
E18U31_NOW = FIX / "E18U31"

ARRAY = EndpointCreds(host="10.132.30.121", username="3paradm", password=SecretStr("pw"))

HEADER = ["Port (N:S:P) *", "VLAN ID *", "iSCSI address *", "Netmask *", "Gateway (optional)"]
_KEYS = ["port", "vlan", "ip", "netmask", "gateway"]


def _rack13_view() -> PortNetworkView:
    reads = {
        "showsys": "showsys.txt", "showport": "showport.txt", "showport -iscsi": "showport_iscsi.txt",
        "showport -iscsivlans": "showport_iscsivlans.txt", "showport -rcip": "showport_rcip.txt",
        "showport -file": "showport_file.txt", "shownet": "shownet.txt", "showhost -d": "showhost_d.txt",
    }

    class _Cli:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def run(self, cmd: str) -> str:
            return (RACK13 / reads[cmd]).read_text()

    return iscsi_network.read_port_network(ARRAY, array_cli_factory=lambda _c: _Cli())


def _req(nsp="0:4:2", vlan=2999, ip="192.0.2.10", mask="255.255.255.0", gw="192.0.2.1") -> IscsiVlanRequest:
    return IscsiVlanRequest(nsp=nsp, vlan_id=vlan, ip=ip, netmask=mask, gateway=gw)


def _approval(save_fn) -> Approval:
    return Approval(run_id="r1", purpose="iscsi_vlans", arrays={"A": ARRAY}, save_record=save_fn)


_RACK13_READS = {
    "showsys": "showsys.txt", "showport": "showport.txt", "showport -iscsi": "showport_iscsi.txt",
    "showport -iscsivlans": "showport_iscsivlans.txt", "showport -rcip": "showport_rcip.txt",
    "showport -file": "showport_file.txt", "shownet": "shownet.txt", "showhost -d": "showhost_d.txt",
}


class _FakePortWriter:
    """In-memory fake of ArrayPortCliClient simulating R2 reads and iSCSI VLAN writes."""

    def __init__(
        self,
        vlans_text: str,
        iscsi_text: str,
        *,
        on_write=None,
        fail_on: dict[str, Exception] | None = None,
    ) -> None:
        self._outputs: dict[str, str] = {
            cmd: (RACK13 / fname).read_text() for cmd, fname in _RACK13_READS.items()
        }
        self._outputs["showport -iscsivlans"] = vlans_text
        self._outputs["showport -iscsi"] = iscsi_text
        self._on_write = on_write
        self._fail_on = fail_on or {}
        self.drop_from_readback: set[tuple[str, int]] = set()
        self.corrupt_untagged_on: dict[str, tuple[str, str]] = {}
        self.writes: list[str] = []
        self.reads: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def run(self, command: str) -> str:
        self.reads.append(command)
        if command in self._outputs:
            return self._outputs[command]
        raise AssertionError(f"unexpected read: {command}")

    def write(self, command: str) -> str:
        if self._on_write is not None:
            self._on_write(command)
        self.writes.append(command)
        if command in self._fail_on:
            raise self._fail_on[command]
        # Parse `controliscsiport addr <ip> <mask> -vlan <tag> -f <nsp>`
        parts = command.split()
        ip, mask, vlan, nsp = parts[2], parts[3], int(parts[5]), parts[7]
        if nsp in self.corrupt_untagged_on:
            old_tok, new_tok = self.corrupt_untagged_on[nsp]
            self._outputs["showport -iscsivlans"] = self._outputs["showport -iscsivlans"].replace(old_tok, new_tok)
            self._outputs["showport -iscsi"] = self._outputs["showport -iscsi"].replace(old_tok, new_tok)
        if (nsp, vlan) not in self.drop_from_readback:
            row = f"{nsp} {vlan:>8d} {ip:<15s} {mask:<17s} 0.0.0.0        1500    42   42 0.0.0.0        3205\n"
            self._outputs["showport -iscsivlans"] = self._outputs["showport -iscsivlans"].rstrip("\n") + "\n" + row
            # Simulate real OS 10.6.0 behaviour on an unset port (0:4:2): showport -iscsi displays VLAN IP without '*'
            self._outputs["showport -iscsi"] = self._outputs["showport -iscsi"].replace(
                f"{nsp} offline 0.0.0.0", f"{nsp} ready   {ip}",
            )
        return ""


def _workbook(rows: list[dict[str, str]]) -> bytes:
    data = init_sheet.compose_workbook_bytes(
        base=None, init={"serial_number": "CZ2D3209YV", "mgmt_ipv4": "10.132.30.121"},
        targets={"prov_array_host": "10.132.30.121", "prov_array_user": "3paradm", "prov_array_password": "pw",
                 "prov_vcenter_host": "vc", "prov_vcenter_user": "u", "prov_vcenter_password": "p"},
        volumes=[{"name": "zz_vl_vol01", "size_gib": "1"}], hostsets=[{"name": "zz_vl_hs"}], hosts=[])
    wb = load_workbook(io.BytesIO(data))
    if "iSCSI network" in wb.sheetnames:
        del wb["iSCSI network"]
    ws = wb.create_sheet("iSCSI network")
    ws.append(["Fill this only when the tool should add VLAN-tagged iSCSI addresses to this array's iSCSI ports."])
    ws.append(HEADER)
    for r in rows:
        ws.append([r.get(k, "") for k in _KEYS])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# ------------------------------------------------------------------ plan_objects_for & apply_iscsi_vlans


def test_plan_objects_for_extracts_creates_only():
    view = _rack13_view()
    view.vlans = [IscsiVlanInterface(nsp="0:4:1", vlan_id=120, ip="192.0.2.11", netmask="255.255.255.0")]
    reqs = [_req("0:4:1", 120, "192.0.2.11", gw=""), _req("0:4:2", 2999, "192.0.2.10")]
    plan = iscsi_network.plan_iscsi_vlans(reqs, view)
    objects = plan_objects_for(plan, reqs)
    assert objects == PortPlanObjects(
        families=frozenset({"iscsi_vlan"}),
        iscsi_vlans=(IscsiVlanTarget(nsp="0:4:2", vlan_id=2999, ip="192.0.2.10", netmask="255.255.255.0"),),
    )


def test_apply_happy_path_single_and_multi_row_with_untagged_check():
    view = _rack13_view()
    view.vlans = [IscsiVlanInterface(nsp="1:4:2", vlan_id=130, ip="198.51.100.12", netmask="255.255.255.0")]
    reqs = [
        _req("0:4:2", 2999, "192.0.2.10", gw="192.0.2.1"),   # unset port + gateway (gateway must NOT be sent)
        _req("1:4:2", 130, "198.51.100.12", gw=""),           # already exists
        _req("0:4:1", 2999, "192.0.2.11", gw="192.0.2.1"),   # port WITH untagged address 10.93.18.10
    ]
    plan = iscsi_network.plan_iscsi_vlans(reqs, view).model_copy(update={"plan_id": "plan-ok"})
    saved: list[IscsiVlanApplyResult] = []
    # Include the already-existing VLAN 130 on 1:4:2 in live pre-flight output too
    vlans_with_existing = (
        (RACK13 / "showport_iscsivlans.txt").read_text().rstrip("\n")
        + "\n1:4:2      130 198.51.100.12   255.255.255.0     0.0.0.0        1500    42   42 0.0.0.0        3205\n"
    )
    writer = _FakePortWriter(
        vlans_text=vlans_with_existing,
        iscsi_text=(RACK13 / "showport_iscsi.txt").read_text(),
    )
    result = apply_iscsi_vlans(
        _approval(lambda m: saved.append(m.model_copy(deep=True))),
        IscsiVlanInputs(plan=plan, view_before=view, requests=reqs),
        writer_factory=lambda _a, _o: writer,
    )
    assert result.error is None
    assert [(o.nsp, o.vlan_id, o.status) for o in result.outcomes] == [
        ("0:4:2", 2999, "created"),
        ("1:4:2", 130, "exists"),
        ("0:4:1", 2999, "created"),
    ]
    assert writer.writes == [
        "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 2999 -f 0:4:2",
        "controliscsiport addr 192.0.2.11 255.255.255.0 -vlan 2999 -f 0:4:1",
    ]
    assert not any(" gw " in w or "offline" in w for w in writer.writes)
    # Last-added-first removal set; exists row never included
    assert result.removals == [
        "controliscsiport delete -vlan 2999 -f 0:4:1",
        "controliscsiport delete -vlan 2999 -f 0:4:2",
    ]
    assert saved


def test_pre_write_undo_persisted_before_each_send_and_save_error_aborts_before_send():
    view = _rack13_view()
    reqs = [_req("0:4:2", 2999, "192.0.2.10", gw=""), _req("1:4:2", 2999, "192.0.2.12", gw="")]
    plan = iscsi_network.plan_iscsi_vlans(reqs, view).model_copy(update={"plan_id": "plan-undo"})
    events_order: list[str] = []
    save_calls = 0

    def save(model: Any) -> None:
        nonlocal save_calls
        save_calls += 1
        events_order.append(f"save:{','.join(model.removals)}")
        # Fail right before the second write (third save call: pre-row1, post-row1, pre-row2)
        if save_calls == 3:
            raise ApplyRecordError("disk full")

    writer = _FakePortWriter(
        vlans_text=(RACK13 / "showport_iscsivlans.txt").read_text(),
        iscsi_text=(RACK13 / "showport_iscsi.txt").read_text(),
        on_write=lambda cmd: events_order.append(f"write:{cmd}"),
    )
    result = apply_iscsi_vlans(
        _approval(save),
        IscsiVlanInputs(plan=plan, view_before=view, requests=reqs),
        writer_factory=lambda _a, _o: writer,
    )
    assert events_order[0] == "save:controliscsiport delete -vlan 2999 -f 0:4:2"
    assert events_order[1].startswith("write:controliscsiport addr 192.0.2.10")
    assert result.error is not None and "disk full" in result.error
    # Row 2 was NEVER sent; row 1's outcome & removal line are preserved; unsent row 2 has no removal line
    assert len(writer.writes) == 1
    assert [(o.nsp, o.status) for o in result.outcomes] == [("0:4:2", "created"), ("1:4:2", "failed")]
    assert result.removals == ["controliscsiport delete -vlan 2999 -f 0:4:2"]


def test_read_back_stops_if_vlan_missing_or_untagged_address_changed():
    view = _rack13_view()
    reqs = [_req("0:4:1", 2999, "192.0.2.11", gw=""), _req("1:4:1", 2999, "192.0.2.12", gw="")]
    plan = iscsi_network.plan_iscsi_vlans(reqs, view).model_copy(update={"plan_id": "plan-rb"})

    # 1. Missing VLAN on read-back
    missing_writer = _FakePortWriter(
        vlans_text=(RACK13 / "showport_iscsivlans.txt").read_text(),
        iscsi_text=(RACK13 / "showport_iscsi.txt").read_text(),
    )
    missing_writer.drop_from_readback = {("0:4:1", 2999)}
    res_missing = apply_iscsi_vlans(
        _approval(lambda _m: None),
        IscsiVlanInputs(plan=plan, view_before=view, requests=reqs),
        writer_factory=lambda _a, _o: missing_writer,
    )
    assert res_missing.error is not None and "did not find VLAN 2999 on 0:4:1" in res_missing.error
    assert len(missing_writer.writes) == 1
    assert res_missing.removals == ["controliscsiport delete -vlan 2999 -f 0:4:1"]
    assert [(o.nsp, o.status) for o in res_missing.outcomes] == [("0:4:1", "failed")]

    # 2. Untagged base address changed on read-back (including mask-only change showing full tuple)
    corrupt_writer = _FakePortWriter(
        vlans_text=(RACK13 / "showport_iscsivlans.txt").read_text(),
        iscsi_text=(RACK13 / "showport_iscsi.txt").read_text(),
    )
    corrupt_writer.corrupt_untagged_on = {"0:4:1": ("255.255.254.0", "255.255.255.0")}
    res_corrupt = apply_iscsi_vlans(
        _approval(lambda _m: None),
        IscsiVlanInputs(plan=plan, view_before=view, requests=reqs),
        writer_factory=lambda _a, _o: corrupt_writer,
    )
    assert res_corrupt.error is not None and "untagged base address on 0:4:1 changed" in res_corrupt.error
    assert "was 10.93.18.10/23 (gateway 10.93.18.1), now 10.93.18.10/24 (gateway 10.93.18.1)" in res_corrupt.error
    assert len(corrupt_writer.writes) == 1
    assert res_corrupt.removals == ["controliscsiport delete -vlan 2999 -f 0:4:1"]


def test_array_error_mid_apply_keeps_removal_line_and_stops():
    view = _rack13_view()
    reqs = [
        _req("0:4:2", 2999, "192.0.2.10", gw=""),
        _req("1:4:2", 2999, "192.0.2.12", gw=""),
        _req("0:4:1", 2999, "192.0.2.11", gw=""),
    ]
    plan = iscsi_network.plan_iscsi_vlans(reqs, view).model_copy(update={"plan_id": "plan-mid"})
    fail_cmd = "controliscsiport addr 192.0.2.12 255.255.255.0 -vlan 2999 -f 1:4:2"
    writer = _FakePortWriter(
        vlans_text=(RACK13 / "showport_iscsivlans.txt").read_text(),
        iscsi_text=(RACK13 / "showport_iscsi.txt").read_text(),
        fail_on={fail_cmd: ArrayCliError("Error: VLAN already configured")},
    )
    res = apply_iscsi_vlans(
        _approval(lambda _m: None),
        IscsiVlanInputs(plan=plan, view_before=view, requests=reqs),
        writer_factory=lambda _a, _o: writer,
    )
    assert res.error is not None and "Stopped at 1:4:2 VLAN 2999" in res.error
    assert len(writer.writes) == 2
    assert [(o.nsp, o.status) for o in res.outcomes] == [("0:4:2", "created"), ("1:4:2", "failed")]
    assert res.removals == [
        "controliscsiport delete -vlan 2999 -f 1:4:2",
        "controliscsiport delete -vlan 2999 -f 0:4:2",
    ]


def test_apply_refuses_plan_with_conflicts_and_preflight_existing_vlan():
    view = _rack13_view()
    bad_reqs = [_req("2:4:1", 2999, "192.0.2.10", gw="")]
    bad_plan = iscsi_network.plan_iscsi_vlans(bad_reqs, view)
    res_bad = apply_iscsi_vlans(
        _approval(lambda _m: None),
        IscsiVlanInputs(plan=bad_plan, view_before=view, requests=bad_reqs),
        writer_factory=lambda _a, _o: pytest.fail("writer must not open for conflicted plan"),
    )
    assert res_bad.error is not None and "conflicts" in res_bad.error

    # Pre-flight detects VLAN 2999 already present on 0:4:2 (tagged fixture)
    reqs = [_req("0:4:2", 2999, "192.0.2.10", gw="")]
    plan = iscsi_network.plan_iscsi_vlans(reqs, view).model_copy(update={"plan_id": "plan-pre"})
    pre_writer = _FakePortWriter(
        vlans_text=(TAGGED / "showport_iscsivlans.txt").read_text(),
        iscsi_text=(TAGGED / "showport_iscsi.txt").read_text(),
    )
    res_pre = apply_iscsi_vlans(
        _approval(lambda _m: None),
        IscsiVlanInputs(plan=plan, view_before=view, requests=reqs),
        writer_factory=lambda _a, _o: pre_writer,
    )
    assert res_pre.error is not None and "array changed since this plan was built" in res_pre.error
    assert pre_writer.writes == [] and res_pre.removals == []


def test_preflight_replan_refuses_all_four_stale_plan_drift_cases():
    """SPEC-024 R4 / LESSONS 37: pre-flight runs full R2 reads + re-plan and refuses with zero writes when
    (1) planned IP became another port's untagged address, (2) target port became peer-enabled,
    (3) target port's untagged address changed, or (4) an `exists` row was deleted since preview."""
    view = _rack13_view()
    base_vlans = (RACK13 / "showport_iscsivlans.txt").read_text()
    base_iscsi = (RACK13 / "showport_iscsi.txt").read_text()

    # Case 1: planned IP 192.0.2.10 became 1:4:2's untagged address
    reqs1 = [_req("0:4:2", 2999, "192.0.2.10", gw="")]
    plan1 = iscsi_network.plan_iscsi_vlans(reqs1, view).model_copy(update={"plan_id": "p-ip"})
    iscsi_ip_taken = base_iscsi.replace(
        "1:4:2 offline 0.0.0.0     0.0.0.0           0.0.0.0",
        "1:4:2 ready   192.0.2.10  255.255.255.0     0.0.0.0",
    )
    assert iscsi_ip_taken != base_iscsi
    vlans_ip_taken = base_vlans.rstrip("\n") + (
        "\n1:4:2 untagged 192.0.2.10     255.255.255.0     0.0.0.0        1500    42   42 0.0.0.0        3205\n"
    )
    w1 = _FakePortWriter(vlans_text=vlans_ip_taken, iscsi_text=iscsi_ip_taken)
    r1 = apply_iscsi_vlans(_approval(lambda _m: None), IscsiVlanInputs(plan=plan1, view_before=view, requests=reqs1),
                           writer_factory=lambda _a, _o: w1)
    assert r1.error is not None and "already in use" in r1.error and w1.writes == [] and r1.removals == []

    # Case 2: target port 0:4:2 became peer-enabled (Peer_Enabled Y)
    peer_lines = [
        ln.rstrip()[:-1] + "Y" if ln.startswith("0:4:2 ") and ln.rstrip().endswith("N") else ln
        for ln in base_iscsi.splitlines()
    ]
    iscsi_peer = "\n".join(peer_lines) + "\n"
    assert iscsi_peer != base_iscsi
    w2 = _FakePortWriter(vlans_text=base_vlans, iscsi_text=iscsi_peer)
    r2 = apply_iscsi_vlans(_approval(lambda _m: None), IscsiVlanInputs(plan=plan1, view_before=view, requests=reqs1),
                           writer_factory=lambda _a, _o: w2)
    assert r2.error is not None and "peer-enabled" in r2.error and w2.writes == [] and r2.removals == []

    # Case 3: target port 0:4:1's untagged base address changed before apply (non-colliding IP drift)
    reqs3 = [_req("0:4:1", 2999, "192.0.2.11", gw="")]
    plan3 = iscsi_network.plan_iscsi_vlans(reqs3, view).model_copy(update={"plan_id": "p-untagged"})
    w3 = _FakePortWriter(
        vlans_text=base_vlans.replace("10.93.18.10", "10.93.18.88"),
        iscsi_text=base_iscsi.replace("10.93.18.10", "10.93.18.88"),
    )
    r3 = apply_iscsi_vlans(_approval(lambda _m: None), IscsiVlanInputs(plan=plan3, view_before=view, requests=reqs3),
                           writer_factory=lambda _a, _o: w3)
    assert r3.error is not None and "untagged base address on 0:4:1 changed" in r3.error
    assert "10.93.18.10/23" in r3.error and "10.93.18.88/23" in r3.error
    assert w3.writes == [] and r3.removals == []

    # Case 4: an `exists` row was deleted on the array between preview and apply
    view_with_existing = view.model_copy(deep=True)
    view_with_existing.vlans = [IscsiVlanInterface(nsp="1:4:2", vlan_id=130, ip="198.51.100.12", netmask="255.255.255.0")]
    reqs4 = [_req("1:4:2", 130, "198.51.100.12", gw=""), _req("0:4:2", 2999, "192.0.2.10", gw="")]
    plan4 = iscsi_network.plan_iscsi_vlans(reqs4, view_with_existing).model_copy(update={"plan_id": "p-del"})
    # Live array no longer has VLAN 130 on 1:4:2
    w4 = _FakePortWriter(vlans_text=base_vlans, iscsi_text=base_iscsi)
    r4 = apply_iscsi_vlans(_approval(lambda _m: None), IscsiVlanInputs(plan=plan4, view_before=view_with_existing, requests=reqs4),
                           writer_factory=lambda _a, _o: w4)
    assert r4.error is not None and "planned differently" in r4.error and w4.writes == [] and r4.removals == []


# ------------------------------------------------------------------ API route, approval gate, crash recovery


def test_api_route_enforces_approved_plan_and_runs_apply(tmp_path: Path, monkeypatch):
    store = SqliteRunStore(tmp_path / "state.db")
    store.initialize()
    service = OnboardingService(Settings(), store, InMemoryEventBus())
    app = create_app(service=service)
    rows = [{"port": "0:4:2", "vlan": "2999", "ip": "192.0.2.10", "netmask": "255.255.255.0", "gateway": "192.0.2.1"}]
    parsed = init_sheet.parse_workbook_bytes(_workbook(rows), mode=RunMode.PROVISION_ONLY)
    run = service.create_run(parsed.work_item, mode=RunMode.PROVISION_ONLY, provisioning_intent=parsed.provisioning_intent)

    view = _rack13_view()
    monkeypatch.setattr(iscsi_network, "read_port_network", lambda _creds: view)
    writer = _FakePortWriter(
        vlans_text=(RACK13 / "showport_iscsivlans.txt").read_text(),
        iscsi_text=(RACK13 / "showport_iscsi.txt").read_text(),
    )
    monkeypatch.setattr(iscsi_vlan_apply, "make_port_writer", lambda _a, _o: writer)

    with TestClient(app) as client:
        # Before preview: 409
        r0 = client.post(f"/runs/{run.run_id}/ports/iscsi/apply", json={"approved_plan": "anything"})
        assert r0.status_code == 409 and writer.writes == []

        # Preview stamps plan_id
        rp = client.post(f"/runs/{run.run_id}/ports/preview")
        assert rp.status_code == 200
        preview_ev = None
        for _ in range(200):
            evs = client.get(f"/runs/{run.run_id}/events").json()["events"]
            preview_ev = next((e for e in reversed(evs) if e["event_type"] == "ports.previewed"), None)
            if preview_ev is not None:
                break
            time.sleep(0.01)
        assert preview_ev is not None
        plan_id = preview_ev["data"]["iscsi"]["plan"]["plan_id"]
        assert plan_id

        # Missing / empty / wrong approved_plan -> 409, zero writes
        for body in (None, {}, {"approved_plan": ""}, {"approved_plan": "wrong-id"}):
            resp = client.post(f"/runs/{run.run_id}/ports/iscsi/apply", json=body)
            assert resp.status_code == 409
        assert writer.writes == []

        # Valid approved_plan -> 200, writes once, emits ports.iscsi.applied, consumes held plan
        ok = client.post(f"/runs/{run.run_id}/ports/iscsi/apply", json={"approved_plan": plan_id})
        assert ok.status_code == 200
        applied = []
        for _ in range(200):
            evs = client.get(f"/runs/{run.run_id}/events").json()["events"]
            applied = [e for e in evs if e["event_type"] == "ports.iscsi.applied"]
            if applied:
                break
            time.sleep(0.01)
        assert len(applied) == 1
        assert applied[0]["data"]["result"]["plan_id"] == plan_id
        assert applied[0]["data"]["result"]["removals"] == ["controliscsiport delete -vlan 2999 -f 0:4:2"]
        assert writer.writes == ["controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 2999 -f 0:4:2"]
        assert service.store.load_artifact(run.run_id, APPLY_RECORD_ARTIFACT) in (None, b"")

        # Re-using the same plan_id is refused (single-use)
        again = client.post(f"/runs/{run.run_id}/ports/iscsi/apply", json={"approved_plan": plan_id})
        assert again.status_code == 409


def test_interrupted_iscsi_apply_recovers_on_reopen(tmp_path: Path):
    store = SqliteRunStore(tmp_path / "state.db")
    store.initialize()
    service = OnboardingService(Settings(), store, InMemoryEventBus())
    rows = [{"port": "0:4:2", "vlan": "2999", "ip": "192.0.2.10", "netmask": "255.255.255.0", "gateway": ""}]
    parsed = init_sheet.parse_workbook_bytes(_workbook(rows), mode=RunMode.PROVISION_ONLY)
    run = service.create_run(parsed.work_item, mode=RunMode.PROVISION_ONLY, provisioning_intent=parsed.provisioning_intent)

    save = service.coordinator.apply_record(run.run_id, "ports.iscsi.apply.failed")
    save(IscsiVlanApplyResult(
        plan_id="p1", array="rack13-ARCUS",
        removals=["controliscsiport delete -vlan 2999 -f 0:4:2"],
    ))
    service.coordinator.set_state(run, RunStatus.RUNNING)

    reopened = service.get_run(run.run_id)
    assert reopened.status == RunStatus.RETRYABLE_FAILURE
    failed = [e for e in service.list_events(run.run_id) if e.event_type == "ports.iscsi.apply.failed"]
    assert len(failed) == 1
    assert failed[0].data["result"]["removals"] == ["controliscsiport delete -vlan 2999 -f 0:4:2"]


# ------------------------------------------------------------------ As-built multi-apply merge


def test_asbuilt_merges_multiple_iscsi_applies_and_stays_unchanged_for_copy_paste_only(tmp_path: Path):
    from types import SimpleNamespace

    events = [
        SimpleNamespace(
            event_type="ports.iscsi.apply.failed",
            data={"result": {
                "plan_id": "p1", "array": "DHCI_B10K",
                "outcomes": [{"nsp": "0:4:1", "vlan_id": 120, "status": "created", "detail": "ok"},
                             {"nsp": "1:4:1", "vlan_id": 120, "status": "failed", "detail": "timeout"}],
                "removals": ["controliscsiport delete -vlan 120 -f 1:4:1",
                             "controliscsiport delete -vlan 120 -f 0:4:1"],
                "error": "Stopped at 1:4:1 VLAN 120: timeout",
            }},
            created_at="t1",
        ),
        SimpleNamespace(
            event_type="ports.iscsi.applied",
            data={"result": {
                "plan_id": "p2", "array": "DHCI_B10K",
                "outcomes": [{"nsp": "0:4:1", "vlan_id": 120, "status": "exists", "detail": "already set"},
                             {"nsp": "1:4:1", "vlan_id": 120, "status": "created", "detail": "verified"}],
                "removals": ["controliscsiport delete -vlan 120 -f 1:4:1"],
                "error": None,
            }},
            created_at="t2",
        ),
    ]
    from alletra_onboard.application.documents import collect

    coord = SimpleNamespace(list_events=lambda run_id: events, list_commands=lambda run_id, since=0: [])
    records = collect.collect_run_records(coord.list_events("r1"), coord.list_commands("r1"))
    data = AsBuiltSnapshot(
        name="DHCI_B10K",
        showport=(E18U31_NOW / "showport.txt").read_text(),
        showport_iscsivlans=(TAGGED / "showport_iscsivlans.txt").read_text(),
        iscsi_network_rows=[_req("0:4:2", 2999, "192.0.2.10", gw="").model_dump()],
        **records,
    )
    assert len(data.iscsi_applies) == 2
    assert ("0:4:1", 120) in data.iscsi_set_up_in_run and ("1:4:1", 120) in data.iscsi_set_up_in_run

    import io

    from alletra_onboard.application.documents.compose import render_document
    from alletra_onboard.domain.asbuilt import documents_for
    from alletra_onboard.domain.workflow import RunMode

    plan = documents_for(RunMode.PROVISION_ONLY, [])[-1]
    raw, _warnings = render_document(plan, data)
    text = "".join(t.text or "" for t in docx.Document(io.BytesIO(raw)).element.body.iter(qn("w:t")))
    assert "iSCSI VLANs applied" in text
    assert "iSCSI VLAN removal command set" in text
    idx_1 = text.index("controliscsiport delete -vlan 120 -f 1:4:1")
    idx_0 = text.index("controliscsiport delete -vlan 120 -f 0:4:1")
    assert idx_1 < idx_0
    assert text.count("controliscsiport delete -vlan 120 -f 1:4:1") == 1

    # Copy-paste-only run: zero apply section added
    copy_only = AsBuiltSnapshot(
        name="DHCI_B10K",
        showport=(E18U31_NOW / "showport.txt").read_text(),
        showport_iscsivlans=(TAGGED / "showport_iscsivlans.txt").read_text(),
        iscsi_network_rows=[_req("0:4:2", 2999, "192.0.2.10", gw="").model_dump()],
    )
    raw2, _ = render_document(plan, copy_only)
    text2 = "".join(t.text or "" for t in docx.Document(io.BytesIO(raw2)).element.body.iter(qn("w:t")))
    assert "iSCSI VLANs applied" not in text2
    assert "iSCSI VLAN removal command set" not in text2
