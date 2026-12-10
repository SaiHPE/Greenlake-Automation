"""SPEC-032 / ADR 0034: AsBuiltSnapshot immutability, secret-freedom, collectors, and artifact persistence."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import SecretStr, ValidationError

from alletra_onboard.adapters.array.cli_client import ALLOWED_COMMANDS
from alletra_onboard.adapters.persistence.sqlite import SqliteRunStore
from alletra_onboard.application.documents import collect
from alletra_onboard.application.documents.asbuilt_parse import parse_asbuilt_fields
from alletra_onboard.application.documents.snapshot import (
    SCHEMA_VERSION,
    AsBuiltSnapshot,
    SwitchRead,
)
from alletra_onboard.application.runs.event_bus import InMemoryEventBus
from alletra_onboard.application.service import OnboardingService
from alletra_onboard.config import Settings
from alletra_onboard.domain.discovery import DiscoveryReport
from alletra_onboard.domain.errors import BrocadeError
from alletra_onboard.domain.models import ArrayWorkItem, DsccSetupConfig, NetworkConfig
from alletra_onboard.domain.provisioning import ProvisioningIntent
from alletra_onboard.domain.shared import EndpointCreds
from alletra_onboard.domain.workflow import RunMode

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def test_snapshot_is_frozen_and_round_trips_json():
    snap = AsBuiltSnapshot(
        name="rack13-ARCUS",
        serial_no="CZ2D2K014S",
        wwn="2FF70002AC02D495",
        mode=RunMode.BOTH,
        selected_steps=["discover", "zoning"],
        switches={"A": SwitchRead(label="A", host="10.132.30.111", outputs={"firmwareshow": "v9.2.0b1"})},
    )
    assert snap.schema_version == SCHEMA_VERSION
    field = "name"
    with pytest.raises(ValidationError):
        setattr(snap, field, "mutated")
    restored = AsBuiltSnapshot.model_validate_json(snap.model_dump_json())
    assert restored == snap


def test_populated_snapshot_json_contains_no_credentials():
    secret_values = ("S3cr3tArrayPw!", "Sw1tchPass!", "GlCl1entSecr3t!", "eyJ.jwt.token")
    snap = AsBuiltSnapshot(
        generated_at=datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
        mode=RunMode.BOTH,
        selected_steps=["greenlake", "discover", "zoning", "provision", "replicate"],
        customer="ACME",
        site="Lab",
        name="rack13-ARCUS",
        serial_no="CZ2D2K014S",
        wwn="2FF70002AC02D495",
        switches={
            "A": SwitchRead(label="A", host="10.132.30.111", outputs={"switchshow": "switchName: SW-A"}),
            "B": SwitchRead(label="B", host="10.132.30.112", read_error="No switch credentials in this run"),
        },
        discovery=DiscoveryReport(),
        commands=[{"at": "2026-12-01T10:00:00Z", "target": "10.0.0.10", "transport": "ssh", "command": "showsys"}],
    )
    dumped = snap.model_dump_json()
    for val in secret_values:
        assert val not in dumped
    field_names = set(AsBuiltSnapshot.model_fields) | set(SwitchRead.model_fields)
    for forbidden in ("password", "client_secret", "secret", "token", "api_key"):
        assert not any(forbidden in f.lower() for f in field_names)


def test_array_wwn_extracted_from_showport_and_showhost_d_collected():
    showport = (FIXTURES / "iscsi_vlan" / "rack13" / "showport.txt").read_text(encoding="utf-8")
    snap = AsBuiltSnapshot(**parse_asbuilt_fields(f"===== $ showport =====\n{showport}\n"))
    assert snap.wwn == "2FF70002AC02D495"
    assert ("showhost_d", "showhost -d") in collect.ASBUILT_LISTINGS
    assert "showhost" in ALLOWED_COMMANDS
    assert "showport" in ALLOWED_COMMANDS


def test_collect_switches_reads_five_commands_handles_missing_creds_and_errors():
    seen: list[tuple[str, list[str]]] = []

    class FakeSwitch:
        def __init__(self, creds: EndpointCreds) -> None:
            self.creds = creds
            self.cmds: list[str] = []

        def __enter__(self):
            if self.creds.host == "10.132.30.112":
                raise BrocadeError("SSH handshake failed")
            return self

        def __exit__(self, *exc):
            return False

        def read(self, cmd: str) -> str:
            self.cmds.append(cmd)
            return f"out:{cmd}"

    def factory(creds: EndpointCreds) -> FakeSwitch:
        sw = FakeSwitch(creds)
        seen.append((creds.host, sw.cmds))
        return sw

    # Both missing -> read_error, never raises
    none_res = collect.collect_switches(None, brocade_factory=factory)
    assert none_res["A"].read_error == "No switch credentials in this run"
    assert none_res["B"].read_error == "No switch credentials in this run"
    assert seen == []

    # Fabric A succeeds, Fabric B raises -> A populated, B records error, never raises
    intent = ProvisioningIntent(
        array=EndpointCreds(host="10.0.0.10", username="u", password=SecretStr("p")),
        vcenter=EndpointCreds(host="vc", username="u", password=SecretStr("p")),
        switch_f1=EndpointCreds(host="10.132.30.111", username="admin", password=SecretStr("p1")),
        switch_f2=EndpointCreds(host="10.132.30.112", username="admin", password=SecretStr("p2")),
    )
    res = collect.collect_switches(intent, brocade_factory=factory)
    assert res["A"].read_error == ""
    assert tuple(res["A"].outputs) == collect.SWITCH_COMMANDS
    assert res["B"].read_error == "SSH handshake failed" and res["B"].outputs == {}


def test_collect_run_records_captures_discover_completed_report():
    report = DiscoveryReport().model_dump(mode="json")
    events = [SimpleNamespace(event_type="discover.completed", data={"report": report}, created_at="t1")]
    records = collect.collect_run_records(events, [])
    snap = AsBuiltSnapshot.model_validate(records)
    assert isinstance(snap.discovery, DiscoveryReport)


async def test_run_asbuilt_persists_asbuilt_snapshot_artifact(tmp_path, monkeypatch):
    class FakeCli:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def run(self, cmd, timeout=None):
            if cmd == "showsys -d":
                return "System Name : SNAP-01\nSerial Number : SGH9\nNumber of Nodes : 2\n"
            if cmd == "showport":
                return (FIXTURES / "iscsi_vlan" / "rack13" / "showport.txt").read_text(encoding="utf-8")
            return ""

    monkeypatch.setattr(collect, "make_array_cli", lambda creds: FakeCli())
    store = SqliteRunStore(tmp_path / "state.db")
    store.initialize()
    svc = OnboardingService(Settings(), store, InMemoryEventBus())
    item = ArrayWorkItem(
        serial_number="SGH9",
        part_number="P1",
        subscription_key="SUB-1",
        service_catalog_region_id="us-west",
        dscc_region_code="us1",
        cloudinit_url="https://169.254.1.1",
        array_name="SNAP-01",
        network=NetworkConfig(
            mgmt_ipv4="10.0.0.10", mask="255.255.255.0", gateway="10.0.0.1", ntp="10.0.0.2", timezone="UTC",
        ),
        dscc_setup=DsccSetupConfig(system_name="SNAP-01", country="US"),
    )
    run = svc.create_run(item)
    svc.start_asbuilt(run.run_id, username="3paradm", password="pw", customer="ACME")
    await svc.wait(run.run_id)

    raw_json = store.load_artifact(run.run_id, "asbuilt_snapshot")
    assert raw_json is not None
    snap = AsBuiltSnapshot.model_validate_json(raw_json)
    assert snap.name == "SNAP-01" and snap.serial_no == "SGH9" and snap.wwn == "2FF70002AC02D495"
    assert snap.customer == "ACME"
    assert snap.switches["A"].read_error == "No switch credentials in this run"
    assert store.load_artifact(run.run_id, "asbuilt_docx.initialisation") is not None
    assert store.load_artifact(run.run_id, "asbuilt_docx") is None
