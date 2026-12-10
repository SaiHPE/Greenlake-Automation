"""Opt-in iSCSI VLAN direct apply on array ports (ADR 0017 amended 2026-11-17, ADR 0025, SPEC-024 R4/R5).

Copy-paste remains visible and usable by default, and the change-window gateway command set is never
executed by the tool. When the operator reviews a conflict-free iSCSI VLAN plan, ticks approval and
opts in, this module:
1. builds `PortPlanObjects` scoped strictly to the `iscsi_vlan` family and exact `create` rows,
2. verifies pre-flight `showport -iscsivlans` has none of the planned new `(nsp, vlan_id)` rows yet,
3. before each `create` row: prepends its `controliscsiport delete -vlan <tag> -f <n:s:p>` removal
   line (last-first order) and persists the in-progress result to `apply_in_progress` BEFORE sending
   (ADR 0025 condition 4, STANDARD S5),
4. sends the single approved `controliscsiport addr <ip> <mask> -vlan <tag> -f <nsp>` form through
   `make_port_writer` (ADR 0025 condition 1–3, 6–7),
5. after EACH write: reads `showport -iscsivlans` and `showport -iscsi` over the same session to
   confirm the new VLAN matches the planned IP/prefix AND the port's untagged base address is
   unchanged from `view_before` (ADR 0017 #6, ADR 0025 condition 5).
"""

from __future__ import annotations

import asyncio
import ipaddress
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any

from alletra_onboard.application.provisioning.discovery import (
    parse_iscsi_untagged_ports,
    parse_iscsi_vlans,
    parse_showport_iscsi,
)
from alletra_onboard.application.provisioning.iscsi_network import (
    delete_line,
    differences,
    plan_iscsi_vlans,
    read_port_network_on,
    untagged_addresses,
)
from alletra_onboard.application.provisioning.port_writer_factory import make_port_writer
from alletra_onboard.application.runs.apply_record import try_save_record
from alletra_onboard.application.runs.coordinator import (
    RunCoordinator,
    StepPreconditionError,
    check_approval,
)
from alletra_onboard.domain import events
from alletra_onboard.domain.approval import Approval, ApprovalError, SaveRecord
from alletra_onboard.domain.array_parse import answered_error
from alletra_onboard.domain.errors import ApplyRecordError, DeviceError
from alletra_onboard.domain.models import RunRecord, RunStatus, WorkflowPhase
from alletra_onboard.domain.network import (
    IscsiNetworkPlan,
    IscsiPortAddress,
    IscsiVlanAction,
    IscsiVlanApplyResult,
    IscsiVlanOutcome,
    IscsiVlanRequest,
    PortNetworkView,
)
from alletra_onboard.domain.plan_objects import IscsiVlanTarget, PortPlanObjects, PortWriteFamily

__all__ = [
    "IscsiVlanInputs",
    "apply_iscsi_vlans",
    "plan_objects_for",
    "run_iscsi_apply",
    "start_approved_apply",
]


@dataclass(frozen=True)
class IscsiVlanInputs:
    """Frozen inputs held in memory between preview and opt-in apply (LESSONS 6)."""

    plan: IscsiNetworkPlan
    view_before: PortNetworkView
    requests: list[IscsiVlanRequest]


@dataclass
class _ApplyContext:
    writer: Any
    view_before: PortNetworkView
    result: IscsiVlanApplyResult
    save: SaveRecord
    progress: Callable[[str], None] | None

    def report(self, message: str) -> None:
        if self.progress is not None:
            self.progress(message)


def _prefix_len(mask: str) -> int | None:
    try:
        return ipaddress.ip_network(f"0.0.0.0/{mask}").prefixlen
    except ValueError:
        return None


def _untagged_tuple(nsp: str, ports: list[IscsiPortAddress]) -> tuple[str, int | None, str]:
    port = next((p for p in ports if p.nsp == nsp), None)
    if port is None or not port.ip:
        return ("", None, "")
    return (port.ip, _prefix_len(port.netmask), port.gateway)


def _fmt_untagged(entry: tuple[str, int | None, str]) -> str:
    ip, prefix, gw = entry
    if not ip:
        return "none"
    addr = f"{ip}/{prefix}" if prefix is not None else ip
    return f"{addr} (gateway {gw or 'none'})"


def plan_objects_for(plan: IscsiNetworkPlan, requests: list[IscsiVlanRequest]) -> PortPlanObjects:
    """Extract the exact `(nsp, vlan_id, ip, netmask)` targets for `create` actions only."""
    by_key = {(r.nsp, r.vlan_id): r for r in requests}
    targets: list[IscsiVlanTarget] = []
    for action in plan.actions:
        if action.state != "create":
            continue
        req = by_key.get((action.nsp, action.vlan_id))
        if req is None:
            raise ValueError(f"Plan action {action.nsp} VLAN {action.vlan_id} has no matching sheet row.")
        targets.append(IscsiVlanTarget(nsp=req.nsp, vlan_id=req.vlan_id, ip=req.ip, netmask=req.netmask))
    families: frozenset[PortWriteFamily] = frozenset({"iscsi_vlan"}) if targets else frozenset()
    return PortPlanObjects(families=families, iscsi_vlans=tuple(targets))


def _action_signatures(plan: IscsiNetworkPlan) -> list[tuple[str, int, str, str]]:
    return [(a.nsp, a.vlan_id, a.state, a.cli) for a in plan.actions]


def _preflight_check(
    writer: Any,
    inputs: IscsiVlanInputs,
    array: str,
) -> tuple[PortNetworkView | None, str | None]:
    """SPEC-024 R4 / LESSONS 37: re-read R2 over `writer`, re-plan, and refuse with zero writes if
    any conflict appeared, any action's judgement changed, or a target port's untagged address drifted."""
    fresh_view = read_port_network_on(writer, array)
    fresh_plan = plan_iscsi_vlans(inputs.requests, fresh_view)
    if fresh_plan.blockers:
        return None, (
            f"The array changed since this plan was built: {'; '.join(fresh_plan.blockers)} "
            "Read the array again before applying; nothing was changed."
        )
    if _action_signatures(fresh_plan) != _action_signatures(inputs.plan):
        return None, (
            f"The array changed since this plan was built on {array}: one or more rows would now be "
            "planned differently. Read the array again before applying; nothing was changed."
        )
    for action in inputs.plan.actions:
        if action.state != "create":
            continue
        was = _untagged_tuple(action.nsp, inputs.view_before.iscsi_ports)
        now = _untagged_tuple(action.nsp, fresh_view.iscsi_ports)
        if now != was:
            return None, (
                f"The untagged base address on {action.nsp} changed since this plan was built "
                f"(was {_fmt_untagged(was)}, now {_fmt_untagged(now)}). "
                "Read the array again before applying; nothing was changed."
            )
    return fresh_view, None


def _read_back_row(
    writer: Any,
    req: IscsiVlanRequest,
    before_untagged: tuple[str, int | None, str],
) -> str | None:
    vlans_text = writer.run("showport -iscsivlans")
    if answered_error(vlans_text):
        first = vlans_text.strip().splitlines()[0]
        return f"Read-back of `showport -iscsivlans` failed: {first}."
    iscsi_text = writer.run("showport -iscsi")
    if answered_error(iscsi_text):
        first = iscsi_text.strip().splitlines()[0]
        return f"Read-back of `showport -iscsi` failed: {first}."
    vlans = parse_iscsi_vlans(vlans_text)
    iscsi_ports = untagged_addresses(
        parse_showport_iscsi(iscsi_text),
        parse_iscsi_untagged_ports(vlans_text),
        vlans,
    )
    have = next((v for v in vlans if v.nsp == req.nsp and v.vlan_id == req.vlan_id), None)
    if have is None:
        return f"Read-back did not find VLAN {req.vlan_id} on {req.nsp} after writing."
    if diffs := differences(have, req):
        return f"Read-back on {req.nsp} VLAN {req.vlan_id} did not match the plan ({'; '.join(diffs)})."
    after_untagged = _untagged_tuple(req.nsp, iscsi_ports)
    if after_untagged != before_untagged:
        return (
            f"Read-back showed the untagged base address on {req.nsp} changed "
            f"(was {_fmt_untagged(before_untagged)}, now {_fmt_untagged(after_untagged)})."
        )
    return None


def _apply_row(ctx: _ApplyContext, action: IscsiVlanAction, req: IscsiVlanRequest) -> bool:
    undo = action.undo or delete_line(action.nsp, action.vlan_id)
    # ADR 0025 condition 4 / STANDARD S5: record removal line (last-first) BEFORE sending the command.
    ctx.result.removals.insert(0, undo)
    try:
        ctx.save(ctx.result)
    except ApplyRecordError as exc:
        ctx.result.removals.pop(0)
        ctx.result.outcomes.append(IscsiVlanOutcome(
            nsp=action.nsp, vlan_id=action.vlan_id, status="failed",
            detail=f"Could not save undo record before sending: {exc}",
        ))
        ctx.result.error = (
            f"Could not save the undo record before writing {action.nsp} VLAN {action.vlan_id}: {exc}. "
            "Nothing was sent for this row."
        )
        return False

    ctx.report(f"Adding {req.ip} on {action.nsp} VLAN {action.vlan_id}…")
    try:
        ctx.writer.write(action.cli)
    except (DeviceError, ApprovalError, ApplyRecordError, ValueError) as exc:
        ctx.result.outcomes.append(IscsiVlanOutcome(
            nsp=action.nsp, vlan_id=action.vlan_id, status="failed", detail=str(exc),
        ))
        ctx.result.error = f"Stopped at {action.nsp} VLAN {action.vlan_id}: {exc}"
        try_save_record(ctx.save, ctx.result)
        return False

    ctx.report(f"Verifying {action.nsp} VLAN {action.vlan_id} on {ctx.result.array}…")
    before_untagged = _untagged_tuple(action.nsp, ctx.view_before.iscsi_ports)
    try:
        mismatch = _read_back_row(ctx.writer, req, before_untagged)
    except (DeviceError, ValueError) as exc:
        mismatch = f"Read-back failed after writing {action.nsp} VLAN {action.vlan_id}: {exc}"
    if mismatch is not None:
        ctx.result.outcomes.append(IscsiVlanOutcome(
            nsp=action.nsp, vlan_id=action.vlan_id, status="failed", detail=mismatch,
        ))
        ctx.result.error = mismatch
        try_save_record(ctx.save, ctx.result)
        return False

    ctx.result.outcomes.append(IscsiVlanOutcome(
        nsp=action.nsp, vlan_id=action.vlan_id, status="created",
        detail=f"{req.ip} {req.netmask} verified on {action.nsp} VLAN {action.vlan_id}",
    ))
    try_save_record(ctx.save, ctx.result)
    return True


def _plan_conflict_error(plan: IscsiNetworkPlan) -> str | None:
    if plan.blockers:
        return "The plan has conflicts that must be resolved first: " + "; ".join(plan.blockers)
    conflicts = [a.reason or f"{a.nsp} VLAN {a.vlan_id}" for a in plan.actions if a.state == "conflict"]
    if conflicts:
        return "The plan has conflicts that must be resolved first: " + "; ".join(conflicts)
    return None


def apply_iscsi_vlans(
    approval: Approval,
    inputs: IscsiVlanInputs,
    *,
    progress: Callable[[str], None] | None = None,
    writer_factory: Callable[[Approval, PortPlanObjects], Any] | None = None,
) -> IscsiVlanApplyResult:
    """Apply an operator-approved iSCSI VLAN plan on the array, reading back after each row."""
    plan = inputs.plan
    array = plan.array or inputs.view_before.name or "the array"
    result = IscsiVlanApplyResult(plan_id=plan.plan_id, array=array)
    if conflict := _plan_conflict_error(plan):
        result.error = conflict
        return result

    save = approval.require_saver()
    by_key = {(r.nsp, r.vlan_id): r for r in inputs.requests}
    creates = [a for a in plan.actions if a.state == "create"]
    if not creates:
        result.outcomes = [
            IscsiVlanOutcome(nsp=a.nsp, vlan_id=a.vlan_id, status="exists", detail=a.reason)
            for a in plan.actions
        ]
        return result

    objects = plan_objects_for(plan, inputs.requests)
    factory = writer_factory or make_port_writer
    try:
        with factory(approval, objects) as writer:
            if progress is not None:
                progress(f"Checking {array} before adding iSCSI VLAN addresses…")
            fresh_view, refusal = _preflight_check(writer, inputs, array)
            if refusal is not None or fresh_view is None:
                result.error = refusal or f"Pre-flight check failed on {array}."
                return result
            ctx = _ApplyContext(writer, fresh_view, result, save, progress)
            for action in plan.actions:
                if action.state == "exists":
                    result.outcomes.append(IscsiVlanOutcome(
                        nsp=action.nsp, vlan_id=action.vlan_id, status="exists", detail=action.reason,
                    ))
                    continue
                if not _apply_row(ctx, action, by_key[(action.nsp, action.vlan_id)]):
                    return result
    except (DeviceError, ApprovalError, ApplyRecordError, ValueError) as exc:
        result.error = str(exc)
        try_save_record(save, result)
    return result


def start_approved_apply(
    coord: RunCoordinator,
    run_id: str,
    held_plans: dict[str, IscsiVlanInputs],
    approved_plan: str | None,
) -> RunRecord:
    """Validate the operator's approval, issue an `iscsi_vlans` Approval, and spawn the apply."""
    run = coord.get_run(run_id)
    intent = coord.get_provisioning_intent(run_id)
    held = held_plans.get(run_id)
    if held is None:
        raise StepPreconditionError("No iSCSI VLAN plan is held — read the array and plan first.")
    if held.requests != list(intent.iscsi_network):
        held_plans.pop(run_id, None)
        raise StepPreconditionError("The sheet changed since the plan was built — read the array again first.")
    if conflict := _plan_conflict_error(held.plan):
        raise StepPreconditionError(conflict)
    if not held.plan.plan_id:
        raise StepPreconditionError("This iSCSI VLAN plan has nothing to add.")
    check_approval(approved_plan, held.plan.plan_id)
    approval = coord.issue_approval(run_id, "iscsi_vlans", {"A": intent.array})
    held_plans.pop(run_id, None)
    coord.spawn(run_id, run_iscsi_apply(coord, run, held, approval), approval=approval)
    return run


async def run_iscsi_apply(
    coord: RunCoordinator,
    run: RunRecord,
    inputs: IscsiVlanInputs,
    approval: Approval,
) -> None:
    """Background worker for opt-in iSCSI VLAN apply."""
    phase = WorkflowPhase.STORAGE_PORTS
    coord.set_state(run, RunStatus.RUNNING, phase)
    coord.emit(
        run.run_id, phase, events.PORTS_ISCSI_APPLY_STARTED,
        f"Adding approved VLAN-tagged iSCSI addresses on {inputs.plan.array or 'the array'}…",
    )
    loop = asyncio.get_running_loop()

    def progress(message: str) -> None:
        loop.call_soon_threadsafe(coord.emit, run.run_id, phase, events.PHASE_PROGRESS, message)

    result = await coord.run_approved(approval, partial(apply_iscsi_vlans, approval, inputs, progress=progress))
    if result.error:
        coord.set_state(run, RunStatus.RETRYABLE_FAILURE, phase)
        coord.emit(
            run.run_id, phase, events.PORTS_ISCSI_APPLY_FAILED,
            result.error, events.IscsiVlanApplyData(result=result),
        )
        return
    created = sum(1 for o in result.outcomes if o.status == "created")
    existed = sum(1 for o in result.outcomes if o.status == "exists")
    summary = f"Added and verified {created} iSCSI VLAN address(es) on {result.array}"
    if existed:
        summary += f" ({existed} already there)"
    coord.set_state(run, RunStatus.READY, phase)
    coord.emit(
        run.run_id, phase, events.PORTS_ISCSI_APPLIED,
        summary + ".", events.IscsiVlanApplyData(result=result),
    )
