"""DocumentSteps — the 'verify'-kind steps: post-init verification and the as-built document.

Both are read-only SSH reads of the array and both run AFTER the run's outcome is decided, so
neither ever changes the run status — a failure here cannot un-succeed an onboarding. The UI reacts
to the emitted events instead.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from pydantic import SecretStr

from alletra_onboard.application.documents import handover
from alletra_onboard.application.documents.collect import (
    CollectorClients,
    OperatorOverrides,
    collect_snapshot,
)
from alletra_onboard.application.documents.compose import render_document
from alletra_onboard.application.documents.snapshot import AsBuiltSnapshot
from alletra_onboard.application.documents.verification import verify
from alletra_onboard.application.provisioning import iscsi_network, peer_ports, peer_ports_read
from alletra_onboard.application.provisioning.clients import make_wsapi_v3
from alletra_onboard.application.replication import read as replication_read
from alletra_onboard.application.runs.coordinator import RunCoordinator, StepPreconditionError
from alletra_onboard.application.snapshots import read as snapshots_read
from alletra_onboard.application.unified_file import read as file_read
from alletra_onboard.domain import events
from alletra_onboard.domain.asbuilt import DocumentKind, DocumentPlan, documents_for
from alletra_onboard.domain.errors import DeviceError
from alletra_onboard.domain.models import ArrayWorkItem, RunRecord, WorkflowPhase
from alletra_onboard.domain.network import IscsiVlanRequest
from alletra_onboard.domain.peer_ports import PeerPortIntent
from alletra_onboard.domain.shared import EndpointCreds


class DocumentSteps:
    def __init__(self, coord: RunCoordinator, *, verify_fn: Callable = verify,
                 read_replication: Callable = replication_read.read_array,
                 read_replication_details: Callable = replication_read.read_group_details,
                 read_file: Callable = file_read.read_array_file,
                 wsapi_v3_factory: Callable = make_wsapi_v3,
                 read_snapshots: Callable = snapshots_read.read_array,
                 read_iscsi_vlans: Callable = iscsi_network.read_iscsi_vlans,
                 read_peer_ports: Callable = peer_ports_read.read_view) -> None:
        self._coord = coord
        self._verify_fn = verify_fn
        self._clients = CollectorClients(
            wsapi_v3=wsapi_v3_factory,
            read_file=read_file,
            read_replication=read_replication,
            read_replication_details=read_replication_details,
            read_snapshots=read_snapshots,
        )
        self._read_iscsi_vlans = read_iscsi_vlans
        self._read_peer_ports = read_peer_ports
        self._asbuilt: dict[tuple[str, DocumentKind], bytes] = {}  # (run_id, kind) -> .docx bytes

    # ------------------------------------------------------------------ post-init verification

    def resolve_credential(self, run_id: str, username: str | None, password: str | None) -> tuple[str, str]:
        """SPEC-008 R2: an explicit pair overrides; otherwise the run's own credential (ADR 0013); with
        neither the step refuses with the sentence the UI shows. A username alone is not a credential."""
        if username and password:
            return username, password
        cred = self._coord.array_credential(run_id)
        if cred.available and cred.secret is not None:
            return cred.username, cred.secret.get_secret_value()
        raise StepPreconditionError(
            "This run holds no array credential — enter the array admin username and password."
        )

    def start_verify(self, run_id: str, *, username: str | None = None, password: str | None = None) -> RunRecord:
        coord = self._coord
        run, item = coord.get_run(run_id), coord.get_work_item(run_id)
        username, password = self.resolve_credential(run_id, username, password)
        coord.spawn(run_id, self._run_verify(run, item, username, password))
        return run

    async def _run_verify(self, run: RunRecord, item: ArrayWorkItem, username: str, password: str) -> None:
        # The run is already COMPLETE; verification is a read-only confidence check and must NEVER
        # change the run status — a failure here can't un-succeed the onboarding.
        coord = self._coord
        coord.emit(run.run_id, WorkflowPhase.CONFIG_VERIFY, events.STEP_STARTED, "Verifying the array configuration over SSH…")
        try:
            report = await asyncio.to_thread(self._verify_fn, item, username, password)
        except Exception as exc:  # never propagate (the guard would mark the run failed)
            coord.emit(
                run.run_id,
                WorkflowPhase.CONFIG_VERIFY,
                events.VERIFY_FAILED,
                f"Verification error: {type(exc).__name__}: {str(exc)[:200]}",
            )
            return
        if not report.reachable:
            coord.emit(run.run_id, WorkflowPhase.CONFIG_VERIFY, events.VERIFY_FAILED, report.error or "Could not reach the array over SSH.")
            return
        iscsi = ""
        rows = self._iscsi_rows(run.run_id)
        creds = EndpointCreds(host=coord.array_host(run.run_id), username=username, password=SecretStr(password))
        if rows:
            # SPEC-024 R6, read-only: the sheet's iSCSI network rows against showport -iscsivlans.
            try:
                vlans = await asyncio.to_thread(self._read_iscsi_vlans, creds)
                report.iscsi_vlans = iscsi_network.verify_iscsi_vlans(rows, vlans)
                present = sum(1 for c in report.iscsi_vlans if c.status == "present")
                iscsi = f" iSCSI VLAN addresses: {present} of {len(rows)} present."
            except (DeviceError, ValueError) as exc:  # one read failing costs its section, not the report
                report.iscsi_vlans_error = f"`showport -iscsivlans` could not be read: {exc}"
                iscsi = " The iSCSI VLAN addresses could not be read."
        peer = self._peer_intent(run.run_id)
        if peer is not None:
            # SPEC-025 R6, read-only: the planned peer ports as the array reads them now.
            view = await asyncio.to_thread(self._read_peer_ports, creds)
            if view.read_error:
                report.peer_ports_error = view.read_error
                iscsi += " The peer ports could not be read."
            else:
                report.peer_ports = peer_ports.verify_peer_ports(peer, view)
                ready = sum(1 for c in report.peer_ports if c.ok)
                iscsi += f" Peer ports: {ready} of {len(report.peer_ports)} ready."
        coord.emit(
            run.run_id,
            WorkflowPhase.CONFIG_VERIFY,
            events.VERIFY_COMPLETED,
            f"Verified the array — {report.passed} OK, {report.mismatches} mismatch(es), "
            f"{report.health_total} health issue(s).{iscsi}",
            events.VerifyData(report=report),
        )

    def _peer_intent(self, run_id: str) -> PeerPortIntent | None:
        intent = self._coord.store.get_provisioning_intent(run_id)
        return intent.peer_ports if intent is not None else None

    def _iscsi_rows(self, run_id: str) -> list[IscsiVlanRequest]:
        intent = self._coord.store.get_provisioning_intent(run_id)
        return list(intent.iscsi_network) if intent is not None else []

    # ------------------------------------------------------------------ as-built document (last step)

    def start_asbuilt(
        self, run_id: str, *, username: str | None = None, password: str | None = None, customer: str = "",
        site: str = "", application_workload: str = "", purpose: str = "",
    ) -> RunRecord:
        coord = self._coord
        run = coord.get_run(run_id)
        # The run's array — the same one verify checks. Not chosen here; see RunCoordinator.array_host.
        host = coord.array_host(run_id)
        username, password = self.resolve_credential(run_id, username, password)
        overrides = OperatorOverrides(
            customer=customer, site=site, application_workload=application_workload, purpose=purpose,
        )
        creds = EndpointCreds(host=host, username=username, password=SecretStr(password))
        coord.spawn(run_id, self._run_asbuilt(run, creds, overrides))
        return run

    async def _run_asbuilt(
        self, run: RunRecord, creds: EndpointCreds, overrides: OperatorOverrides,
    ) -> None:
        # Read-only (SSH show*/checkhealth/showinventory -csvtable + switch reads) -> snapshot +
        # per-stage and Full .docx documents. Never changes run status.
        coord = self._coord
        coord.emit(run.run_id, WorkflowPhase.ASBUILT_DOCUMENT, events.ASBUILT_STARTED,
                   f"Reading {creds.host} (read-only) and building the as-built document…")
        try:
            snapshot = await asyncio.to_thread(
                collect_snapshot, coord, run, creds, overrides=overrides, clients=self._clients,
            )
            rendered = await asyncio.to_thread(self._render_all, snapshot)
            status = self._handover_status(snapshot)
        except Exception as exc:  # report, never propagate (would mark the run failed)
            coord.emit(run.run_id, WorkflowPhase.ASBUILT_DOCUMENT, events.ASBUILT_FAILED,
                       f"As-built generation failed: {type(exc).__name__}: {str(exc)[:200]}")
            return
        coord.save_artifact_best_effort(
            run.run_id, "asbuilt_snapshot", snapshot.model_dump_json().encode("utf-8"),
        )
        serial = snapshot.serial_no or run.serial_number or "array"
        docs: list[events.AsBuiltDocument] = []
        warnings: list[str] = []
        total_size = 0
        for plan, docx_bytes, plan_warnings in rendered:
            self._asbuilt[(run.run_id, plan.kind)] = docx_bytes
            coord.save_artifact_best_effort(run.run_id, f"asbuilt_docx.{plan.kind.value}", docx_bytes)
            total_size += len(docx_bytes)
            docs.append(events.AsBuiltDocument(
                kind=plan.kind.value,
                title=plan.title,
                file_name=f"as-built-{serial}-{plan.kind.value}.docx",
                size_bytes=len(docx_bytes),
            ))
            for w in plan_warnings:
                if w not in warnings:
                    warnings.append(w)
        summary = (
            f"As-built ready for {snapshot.name or snapshot.serial_no or creds.host} — "
            f"{len(docs)} activity document(s)."
        )
        if warnings:
            summary += f" {len(warnings)} item(s) need attention before sending."
        coord.emit(
            run.run_id, WorkflowPhase.ASBUILT_DOCUMENT, events.ASBUILT_GENERATED, summary,
            events.AsBuiltResultData(
                serial=snapshot.serial_no, name=snapshot.name, customer=snapshot.customer,
                size=total_size, warnings=warnings, handover=status, documents=docs,
            ),
        )

    @staticmethod
    def _handover_status(snapshot: AsBuiltSnapshot) -> events.HandoverStatus | None:
        """SPEC-026 R10: the page's Status at handover, from the same reads as the document. None when
        the reads were not made."""
        if snapshot.handover_read_at is None:
            return None
        return handover.summarise(handover.read_from(snapshot))

    @staticmethod
    def _render_all(snapshot: AsBuiltSnapshot) -> list[tuple[DocumentPlan, bytes, list[str]]]:
        has_rc = bool(
            snapshot.replication_tab
            or (snapshot.replication_primary and (snapshot.replication_primary.targets or snapshot.replication_primary.groups)),
        )
        plans = documents_for(snapshot.mode, snapshot.selected_steps, include_replication=has_rc)
        return [(plan, *render_document(plan, snapshot)) for plan in plans]

    def get_asbuilt(self, run_id: str, kind: DocumentKind | None = None) -> bytes | None:
        if kind is not None:
            cached = self._asbuilt.get((run_id, kind))
            if cached is not None:
                return cached
            stored = self._coord.store.load_artifact(run_id, f"asbuilt_docx.{kind.value}")
            if stored is not None:
                self._asbuilt[(run_id, kind)] = stored
            return stored
        # Legacy single-document endpoint: honor pre-BL-67 stored `asbuilt_docx`, otherwise serve
        # the run's last generated activity document without ever combining stages into one file.
        legacy = self._coord.store.load_artifact(run_id, "asbuilt_docx")
        if legacy is not None:
            return legacy
        for candidate in (
            DocumentKind.REPLICATION,
            DocumentKind.DISCOVERY_ZONING_PROVISIONING,
            DocumentKind.INITIALISATION,
        ):
            found = self.get_asbuilt(run_id, candidate)
            if found is not None:
                return found
        return None
