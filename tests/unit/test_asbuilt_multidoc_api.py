"""Multi-document persistence, read-only write-verb scan, and download API tests (SPEC-032 R13)."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from fastapi.testclient import TestClient

from alletra_onboard.adapters.persistence.sqlite import SqliteRunStore
from alletra_onboard.api.app import create_app
from alletra_onboard.application.documents import collect
from alletra_onboard.application.runs.event_bus import InMemoryEventBus
from alletra_onboard.application.service import OnboardingService
from alletra_onboard.config import Settings
from alletra_onboard.domain import events
from alletra_onboard.domain.asbuilt import DocumentKind
from alletra_onboard.domain.models import (
    ArrayWorkItem,
    DsccSetupConfig,
    NetworkConfig,
    WorkflowPhase,
)
from alletra_onboard.domain.provisioning import ProvisioningIntent, VolumeRequest
from alletra_onboard.domain.shared import EndpointCreds
from alletra_onboard.domain.workflow import RunMode

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
RACK13_FABRIC = FIXTURES / "rack13_fabric"

_WRITE_VERB_RE = re.compile(
    r"^(create|set|remove|control|start|stop|ali|zone|cfg(?:add|create|delete|enable|disable|remove|save|transabort))\b",
    re.IGNORECASE,
)


class _RecordingArrayCli:
    def __init__(self, log: list[str]) -> None:
        self._log = log

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def run(self, command: str) -> str:
        self._log.append(command)
        return ""


class _RecordingBrocade:
    def __init__(self, label: str, log: list[str]) -> None:
        self._prefix = "F1" if label == "A" else "F2"
        self._log = log

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, command: str) -> str:
        self._log.append(command)
        p = RACK13_FABRIC / f"{self._prefix}_{command}_2026-12-01.txt"
        return p.read_text(encoding="utf-8") if p.is_file() else ""


def _make_service(tmp_path: Path) -> OnboardingService:
    store = SqliteRunStore(tmp_path / "runs.db")
    store.initialize()
    return OnboardingService(Settings(), store, InMemoryEventBus())


def _item(serial: str = "CZ2D2K014S") -> ArrayWorkItem:
    return ArrayWorkItem(
        serial_number=serial,
        part_number="P1",
        subscription_key="SUB-1",
        service_catalog_region_id="us-west",
        dscc_region_code="us1",
        cloudinit_url="https://169.254.1.1",
        array_name="AlletraMP_Rack13",
        network=NetworkConfig(
            mgmt_ipv4="10.132.30.100", mask="255.255.255.0", gateway="10.132.30.1", ntp="10.132.30.2", timezone="UTC",
        ),
        dscc_setup=DsccSetupConfig(system_name="AlletraMP_Rack13", country="US"),
    )


def test_asbuilt_step_writes_all_stage_docs_and_sends_only_read_commands(tmp_path: Path, monkeypatch):
    svc = _make_service(tmp_path)
    sent_array: list[str] = []
    sent_switch: list[str] = []

    monkeypatch.setattr(collect, "make_array_cli", lambda _creds: _RecordingArrayCli(sent_array))
    monkeypatch.setattr(
        collect, "make_brocade",
        lambda creds: _RecordingBrocade("A" if creds.host == "10.132.30.38" else "B", sent_switch),
    )

    run = svc.create_run(
        _item("CZ2D2K014S"),
        mode=RunMode.PROVISION_ONLY,
        provisioning_intent=ProvisioningIntent(
            array=EndpointCreds(host="10.132.30.100", username="3paradm", password="pw"),
            vcenter=EndpointCreds(host="10.132.30.200", username="administrator@vsphere.local", password="pw"),
            switch_f1=EndpointCreds(host="10.132.30.38", username="admin", password="pw"),
            switch_f2=EndpointCreds(host="10.132.30.40", username="admin", password="pw"),
            volumes=[VolumeRequest(name="vol01", size_gib=10)],
        ),
    )
    asyncio.run(svc.documents._run_asbuilt(run, EndpointCreds(host="10.132.30.100", username="3paradm", password="pw"), collect.OperatorOverrides()))

    # Verify write-verb scan: every single command sent to array or switch is strictly read-only
    assert sent_array, "expected array read commands"
    assert sent_switch, "expected switch read commands"
    for cmd in sent_array + sent_switch:
        verb = cmd.strip().split()[0]
        assert not _WRITE_VERB_RE.match(verb), f"write verb sent during as-built: {cmd!r}"

    # Verify persisted artifacts + event payload documents list (per-activity, no Full)
    assert svc.store.load_artifact(run.run_id, "asbuilt_snapshot") is not None
    assert svc.store.load_artifact(run.run_id, "asbuilt_docx") is None
    assert svc.store.load_artifact(run.run_id, "asbuilt_docx.discovery_zoning_provisioning") is not None
    assert svc.store.load_artifact(run.run_id, "asbuilt_docx.initialisation") is None

    ev = [e for e in svc.list_events(run.run_id) if e.event_type == events.ASBUILT_GENERATED.name][-1]
    kinds = [d["kind"] for d in ev.data["documents"]]
    assert kinds == ["discovery_zoning_provisioning"]

    # Verify API routes for legacy + per-activity kind + 404 for absent kind
    client = TestClient(create_app(svc))
    r_legacy = client.get(f"/runs/{run.run_id}/asbuilt/download")
    assert r_legacy.status_code == 200
    assert 'filename="as-built-CZ2D2K014S.docx"' in r_legacy.headers["content-disposition"]

    r_dzp = client.get(f"/runs/{run.run_id}/asbuilt/discovery_zoning_provisioning/download")
    assert r_dzp.status_code == 200
    assert 'filename="as-built-CZ2D2K014S-discovery_zoning_provisioning.docx"' in r_dzp.headers["content-disposition"]

    r_missing = client.get(f"/runs/{run.run_id}/asbuilt/initialisation/download")
    assert r_missing.status_code == 404


def test_old_run_with_only_asbuilt_docx_downloads_and_stage_kinds_404(tmp_path: Path):
    svc = _make_service(tmp_path)
    run = svc.create_run(_item("OLD001"), mode=RunMode.FULL_ONBOARDING)
    legacy_docx = b"PK\x03\x04legacy-docx-bytes"
    svc.store.save_artifact(run.run_id, "asbuilt_docx", legacy_docx)
    # Emit an old-shape event with no `documents` field
    svc.coordinator.emit(
        run.run_id,
        WorkflowPhase.ASBUILT_DOCUMENT,
        events.ASBUILT_GENERATED,
        "Legacy as-built ready.",
        events.AsBuiltResultData(serial="OLD001", name="old-arr", customer="", size=len(legacy_docx), warnings=[]),
    )

    client = TestClient(create_app(svc))
    r_legacy = client.get(f"/runs/{run.run_id}/asbuilt/download")
    assert r_legacy.status_code == 200
    assert r_legacy.content == legacy_docx

    for stage_kind in (DocumentKind.INITIALISATION, DocumentKind.DISCOVERY_ZONING_PROVISIONING, DocumentKind.REPLICATION):
        r = client.get(f"/runs/{run.run_id}/asbuilt/{stage_kind.value}/download")
        assert r.status_code == 404

    # L2: unknown document kind (including removed 'full') returns 404 (not 422)
    for bad in ("not-a-kind", "full"):
        r_unknown = client.get(f"/runs/{run.run_id}/asbuilt/{bad}/download")
        assert r_unknown.status_code == 404
