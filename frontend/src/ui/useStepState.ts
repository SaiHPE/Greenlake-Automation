import { useMemo } from 'react';
import { isPartnershipResult, RunEvent, RunRecord } from '../api';
import { ServedStep } from '../modes';
import { StepState } from './status';

const rec = (value: unknown): Record<string, unknown> | undefined =>
  typeof value === 'object' && value !== null ? (value as Record<string, unknown>) : undefined;

/**
 * The single progress model.
 *
 * Before this, six step components each derived "is it running / done / failed" from their own
 * reading of `run.status`, while Verify and As-built derived it from event types instead (their
 * backend steps deliberately never touch run status). Two models disagreed at the edges. This is
 * the one place that answers the question, for every step.
 *
 * A step's own events are the primary evidence — they record what actually happened. The run record
 * is consulted only for the step the run is currently on, to catch "running" before its first event
 * lands.
 */

/** Which workflow phases belong to a step. GreenLake spans the whole GL_* chain from PREFLIGHT. */
function owns(step: ServedStep, phase: string): boolean {
  if (phase === step.phase) return true;
  return step.phase === 'PREFLIGHT' && phase.startsWith('GL_');
}

/** The events a step produced — the activity timeline and every derivation read through this. */
export function stepEvents(step: ServedStep | undefined, events: RunEvent[]): RunEvent[] {
  if (!step) return [];
  return events.filter((event) => owns(step, event.phase));
}

interface Signals {
  complete: string[];
  gate: string[];
  /** Report-only events that must not influence the step's state at all. */
  ignore?: string[];
}

// Event types that decide a step's state, per step. Anything matching FAILURE is a failure for any
// step. Events are scanned newest-first, so a retry always overrides an earlier verdict.
//
// Only events that genuinely END a step belong here. Report-only artifacts must NOT: the zoning plan
// and the tier-2 path verification are produced after their step's outcome is already decided, and
// listing them would make a finished step report Action required again. Path verification in
// particular never gates the run (ADR 0010).
const SIGNALS: Record<string, Signals> = {
  greenlake: { complete: ['step.completed'], gate: [] },
  cloudinit: { complete: ['step.completed'], gate: ['operator.review_ready'] },
  dscc: { complete: [], gate: ['operator.credentials_ready'] },
  discover: { complete: ['discover.completed'], gate: [] },
  // SPEC-024 R8: complete when the sheet asks for nothing, everything is on the array, or opt-in iSCSI apply succeeded.
  ports: { complete: ['ports.completed', 'ports.iscsi.applied'], gate: ['ports.previewed'] },
  // The plan and the rendered command set are artifacts of a step whose outcome the check decided;
  // Z-6 (2026-09-16): after "Generate command set" the header read Running because the newest event
  // matched nothing and the run was mid-phase.
  zoning: { complete: ['zoning.proper'], gate: ['zoning.previewed', 'zoning.applied'], ignore: ['zoning.plan', 'zoning.rendered'] },
  provision: {
    complete: ['storage.applied'],
    gate: ['storage.previewed'],
    // Tier-2 path verification reports; it never decides the provisioning step, not even when it
    // cannot run (ADR 0010). Its results are shown in their own panel.
    ignore: ['storage.paths.checking', 'storage.paths.verified', 'storage.paths.failed'],
  },
  verify: { complete: ['verify.completed'], gate: [] },
  asbuilt: { complete: ['asbuilt.generated'], gate: [] },
  // SPEC-016: the preview is the gate (approve, or resolve the findings); apply completes the step.
  // Verify is a read-back report, like path verification: it never decides the step.
  replicate: {
    complete: ['replication.applied'],
    gate: ['replication.previewed'],
    ignore: ['replication.verify.started', 'replication.verified', 'replication.verify.failed'],
  },
  failover_test: { complete: ['failover.completed'], gate: [] },
  // SPEC-023: like replication, the preview is the gate and apply completes the step; the read-back
  // (Check snapshots) is a report.
  snapshots: {
    complete: ['snapshots.applied'],
    gate: ['snapshots.previewed'],
    ignore: ['snapshots.verify.started', 'snapshots.verified', 'snapshots.verify.failed'],
  },
};
const DEFAULT_SIGNALS: Signals = { complete: ['step.completed'], gate: [] };

const FAILURE = /(failed|crashed|stalled)/;
const ACTIVE = /(started|progress|checking)/;
// A device trusted on first contact (or again, by the operator), or refused while the console or a
// readiness check read it, is a note in the step's activity; it never decides the step. A device
// refused during a step does: `device.trust_failed` matches FAILURE.
const REPORT_ONLY = /^device\.(trusted|retrusted|refused)$/;

/**
 * The one mapping from a persisted run status to the shared vocabulary. Used for the run as a whole
 * and for the step the run is currently on. Note `ready` is the IDLE status — it is what a new run
 * gets and what every step returns to on success — so it is not "running".
 */
export function runStatusToState(status: string): StepState {
  if (status === 'running') return 'running';
  if (status === 'waiting_for_operator') return 'action_required';
  if (status === 'retryable_failure' || status === 'terminal_failure') return 'failed';
  if (status === 'succeeded') return 'complete';
  return 'not_started';
}

export function deriveStepState(step: ServedStep, run: RunRecord | null, events: RunEvent[]): StepState {
  // DSCC hands off to the operator inside the cloud console; the run is marked complete afterwards,
  // and that confirmation is the only signal that the step finished.
  if (step.key === 'dscc' && run && (run.status === 'succeeded' || run.current_phase === 'COMPLETE')) {
    return 'complete';
  }

  const signals = SIGNALS[step.key] ?? DEFAULT_SIGNALS;
  const mine = events.filter((event) => owns(step, event.phase));
  // a zoning command set generated after the newest check means the run now waits on the SAN team
  let handedOff = false;
  let ended = false;

  for (let i = mine.length - 1; i >= 0; i -= 1) {
    const event = mine[i];
    const type = event.event_type;
    if (REPORT_ONLY.test(type)) continue;
    if (signals.ignore?.includes(type)) {
      if (type === 'zoning.rendered') handedOff = true;
      // a finished report (replication verify, path check) closes the progress lines that led to it
      if (!ACTIVE.test(type)) ended = true;
      continue;
    }
    if (FAILURE.test(type)) return 'failed';
    // Discovery and zoning report completion (or a gate) even when the read itself failed; the error
    // is in the payload, and the step component surfaces it. Z-7: a zoning check with no array ports.
    if ((signals.complete.includes(type) || signals.gate.includes(type)) && event.data && 'report' in event.data && rec(event.data.report)?.error) return 'failed';
    if (signals.complete.includes(type)) {
      // SPEC-021: setting up the partnership is half the step; the groups are planned after it.
      if (event.event_type === 'replication.applied' && isPartnershipResult(event.data?.result)) return 'action_required';
      // SPEC-024 + SPEC-025: if peer ports were also planned and still pending, keep the step action_required.
      if (event.event_type === 'ports.iscsi.applied') {
        const preview = [...mine.slice(0, i)].reverse().find((e) => e.event_type === 'ports.previewed');
        const peer = preview?.event_type === 'ports.previewed' ? preview.data?.peer : null;
        const peerPending = Boolean(
          peer?.plan?.actions.some((a) => a.state === 'create' || a.state === 'conflict')
          || (peer?.plan?.blockers.length ?? 0) > 0
          || peer?.result?.error,
        );
        if (peerPending) return 'action_required';
      }
      // A GreenLake dry run reports step.completed too, but nothing was written, so the step is not
      // done. The live run emits from GL_VERIFY_DEVICE; the dry run stays on PREFLIGHT.
      if (step.key === 'greenlake' && event.phase === 'PREFLIGHT') return 'not_started';
      return 'complete';
    }
    if (signals.gate.includes(type)) return handedOff ? 'waiting' : 'action_required';
    // a progress line followed by a newer result (the link check's) is history, not "running"
    if (ACTIVE.test(type)) {
      if (!ended) return 'running';
      continue;
    }
    ended = true;
  }

  if (run && owns(step, run.current_phase)) return runStatusToState(run.status);
  return 'not_started';
}

/**
 * A short result summary for the step rail, e.g. "4 ports · 6 adapters".
 *
 * Derived from the SAME newest state-deciding event as the state itself. Asking "did this event
 * ever happen" instead would let the rail say "verified on both fabrics" next to Action required
 * after a re-verify, or "document ready" next to Failed after a failed regeneration.
 */
export function deriveStepHint(step: ServedStep, run: RunRecord | null, events: RunEvent[]): string {
  const signals = SIGNALS[step.key] ?? DEFAULT_SIGNALS;
  const mine = events.filter((event) => owns(step, event.phase));

  const deciding = [...mine]
    .reverse()
    .find(
      (event) =>
        !signals.ignore?.includes(event.event_type) &&
        (FAILURE.test(event.event_type) ||
          signals.complete.includes(event.event_type) ||
          signals.gate.includes(event.event_type)),
    );
  if (!deciding) return '';

  const list = (value: unknown) => (Array.isArray(value) ? value : []);

  switch (deciding.event_type) {
    case 'discover.completed': {
      const report = rec(deciding.data?.report);
      if (report?.error) return 'read failed';
      // Fibre Channel ports only, matching the table the Discovery step shows.
      const fc = (list(report?.array_ports) as { protocol?: string }[]).filter((port) => port.protocol === 'fc').length;
      // SPEC-009: the hint counts the hosts this run is about, as the step does (older runs: vCenter/sheet sourced).
      const hosts = list(report?.hosts) as { in_run?: boolean; sources?: string[] }[];
      const inRun = hosts.filter((h) => h.in_run ?? (h.sources ?? []).some((s) => s === 'vcenter' || s === 'sheet')).length;
      return `${fc} ports · ${inRun} host${inRun === 1 ? '' : 's'} in this run`;
    }
    case 'ports.completed': {
      const iscsiCount = list(deciding.data?.iscsi?.plan?.actions).length;
      const peers = list(deciding.data?.peer?.plan?.actions).length;
      const parts = [
        iscsiCount ? `${iscsiCount} iSCSI address${iscsiCount === 1 ? '' : 'es'}` : '',
        peers ? `${peers} peer port${peers === 1 ? '' : 's'}` : '',
      ].filter(Boolean);
      return parts.length ? `${parts.join(' · ')} in place` : 'nothing to set up';
    }
    case 'ports.previewed': {
      const iscsi = deciding.data?.iscsi;
      const peer = deciding.data?.peer;
      const actions = [
        ...list(iscsi?.plan?.actions),
        ...list(peer?.plan?.actions),
      ] as { state: string }[];
      // a peer plan's blockers already include its conflicts
      const findings =
        (list(iscsi?.plan?.actions) as { state: string }[]).filter((a) => a.state === 'conflict').length +
        list(peer?.plan?.blockers).length +
        (peer?.result?.error ? 1 : 0);
      const todo = actions.filter((a) => a.state === 'create').length;
      return findings ? `${findings} finding${findings === 1 ? '' : 's'} to resolve` : `${todo} to set up`;
    }
    case 'ports.preview.failed':
      return 'array could not be read';
    case 'ports.iscsi.applied': {
      const created = (deciding.data?.result?.outcomes ?? []).filter((o) => o.status === 'created').length;
      return created ? `${created} iSCSI VLAN${created === 1 ? '' : 's'} applied` : 'iSCSI VLANs applied';
    }
    case 'ports.iscsi.apply.failed':
      return 'stopped during iSCSI VLAN apply';
    case 'zoning.proper':
      return 'verified on both fabrics';
    case 'zoning.applied':
      return 'applied on switches · re-check';
    case 'zoning.apply.failed':
      return 'stopped during switch apply';
    case 'zoning.previewed': {
      const report = rec(deciding.data?.report);
      if (report?.error) return 'not checked';
      // Counted per HOST, as the zoning step presents it — the report carries a row per host and
      // fabric, and quoting zones here would contradict the number on the step itself.
      const hosts = new Set<string>();
      (list(report?.expected) as { present: boolean; name: string }[])
        .filter((zone) => !zone.present)
        .forEach((zone) => hosts.add(zone.name.replace(/_(odd|even)$/, '')));
      return hosts.size ? `${hosts.size} host${hosts.size === 1 ? '' : 's'} outstanding` : '';
    }
    case 'storage.applied':
      return 'objects created';
    case 'storage.previewed': {
      // P-22: a plan with blockers is not awaiting anyone's approval.
      const blockers = list(rec(deciding.data?.plan)?.blockers).length;
      return blockers ? `${blockers} blocker${blockers === 1 ? '' : 's'} to resolve` : 'awaiting approval';
    }
    case 'verify.completed': {
      const report = rec(deciding.data?.report);
      const mismatches =
        (list(report?.checks) as { status: string }[]).filter((check) => check.status !== 'pass').length +
        (list(report?.iscsi_vlans) as { status: string }[]).filter((check) => check.status !== 'present').length +
        (report?.iscsi_vlans_error ? 1 : 0) +
        (list(report?.peer_ports) as { ok: boolean }[]).filter((check) => !check.ok).length +
        (report?.peer_ports_error ? 1 : 0);
      return mismatches ? `${mismatches} to review` : 'configuration matches';
    }
    case 'asbuilt.generated':
      return 'document ready';
    case 'replication.previewed': {
      const blockers = list(rec(deciding.data?.plan)?.blockers).length;
      return blockers ? `${blockers} finding${blockers === 1 ? '' : 's'} to resolve` : 'awaiting approval';
    }
    case 'replication.applied':
      return isPartnershipResult(deciding.data?.result) ? 'partnership set up' : 'replication configured';
    case 'replication.preview.failed':
      return 'arrays could not be read';
    case 'replication.apply.failed':
      return 'stopped during configure';
    case 'storage.preview.failed':
      return 'plan could not be built';
    case 'storage.apply.failed':
      return 'stopped during create';
    case 'failover.failed':
      return 'test failed';
    case 'snapshots.previewed': {
      const blockers = list(rec(deciding.data?.plan)?.blockers).length;
      return blockers ? `${blockers} finding${blockers === 1 ? '' : 's'} to resolve` : 'awaiting approval';
    }
    case 'snapshots.applied':
      return 'snapshots taken';
    case 'snapshots.preview.failed':
      return 'array could not be read';
    case 'snapshots.apply.failed':
      return 'stopped during create';
    case 'verify.failed':
      return 'array not reached';
    case 'asbuilt.failed':
      return 'not generated';
    case 'device.trust_failed':
      return 'a device key changed';
    default:
      return '';
  }
}

/** Live state for one step. */
export function useStepState(step: ServedStep | undefined, run: RunRecord | null, events: RunEvent[]) {
  return useMemo(() => {
    if (!step) return { state: 'not_started' as StepState, hint: '' };
    return { state: deriveStepState(step, run, events), hint: deriveStepHint(step, run, events) };
  }, [step, run, events]);
}
