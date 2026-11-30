import { Box, Button, CheckBox, Text } from 'grommet';
import { useState } from 'react';
import {
  applyIscsiVlans,
  IscsiSection,
  IscsiVlanApplyResult,
  RunEvent,
} from '../api';
import { isOf } from '../events';
import { Section, mono } from './blocks';
import { iscsiApprovalLabel, iscsiRemovalText, mergedIscsiRemovals } from './iscsiVlanApplyHelpers';
import { InlineNotification, Surface } from './primitives';
import { downloadText } from './RemovalSets';
import { StatusIndicator } from './status';

/** Copy + download iSCSI VLAN removal command set (rendered inside a Section on Array ports and Finish). */
export function IscsiRemovalBody({
  results,
  runId,
  arrayName,
}: {
  results: IscsiVlanApplyResult[];
  runId: string;
  arrayName?: string;
}) {
  const [copied, setCopied] = useState(false);
  const lines = mergedIscsiRemovals(results);
  if (lines.length === 0) return null;

  const text = iscsiRemovalText(results, runId, arrayName);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  };

  return (
    <Box gap="xsmall" flex={false}>
      <Text size="small" color="text-weak">
        Removes the VLAN-tagged iSCSI addresses this run added, last added first. Removing an interface ends every iSCSI session on it; check showhost -d first. The tool never runs removal commands.
      </Text>
      <Box background="background-contrast" round="xsmall" pad="small" tabIndex={0} style={{ overflowX: 'auto' }}>
        {lines.map((line, i) => (
          <Text key={i} size="small" style={{ ...mono, whiteSpace: 'pre-wrap' }}>{line}</Text>
        ))}
      </Box>
      <Box direction="row" gap="small" wrap>
        <Button size="small" label={copied ? 'Copied' : 'Copy removal set'} onClick={copy} />
        <Button size="small" label="Download .txt" onClick={() => downloadText(`iscsi_vlan_removal_${runId.slice(0, 8)}.txt`, text)} />
      </Box>
    </Box>
  );
}

function IscsiRemovalSet({ results, runId, arrayName }: { results: IscsiVlanApplyResult[]; runId: string; arrayName?: string }) {
  const count = mergedIscsiRemovals(results).length;
  if (count === 0) return null;
  return (
    <Section
      title="iSCSI VLAN removal command set"
      summary={`${count} line${count === 1 ? '' : 's'} to undo the VLAN-tagged iSCSI addresses added on ${arrayName || 'the array'}`}
    >
      <IscsiRemovalBody results={results} runId={runId} arrayName={arrayName} />
    </Section>
  );
}

function ApplyResultSummary({
  result,
  allResults,
  runId,
  onReadAgain,
  running,
}: {
  result: IscsiVlanApplyResult;
  allResults: IscsiVlanApplyResult[];
  runId: string;
  onReadAgain?: () => void;
  running: boolean;
}) {
  const failed = Boolean(result.error);
  return (
    <Box gap="small" flex={false}>
      <InlineNotification
        tone={failed ? 'critical' : 'ok'}
        title={failed ? 'iSCSI VLAN apply stopped with an error' : 'iSCSI VLAN addresses applied and verified'}
        message={
          result.error
            ?? `Every added VLAN-tagged iSCSI address was confirmed on ${result.array || 'the array'} with each port's untagged address unchanged.`
        }
      />
      {result.outcomes.length > 0 && (
        <Box gap="xsmall">
          {result.outcomes.map((outcome) => (
            <Box
              key={`${outcome.nsp}-${outcome.vlan_id}`}
              gap="xxsmall"
              pad={{ bottom: 'xsmall' }}
              border={{ side: 'bottom', color: 'border' }}
            >
              <Box direction="row" gap="small" align="center" wrap>
                <StatusIndicator
                  state={outcome.status === 'failed' ? 'failed' : 'complete'}
                  label={outcome.status === 'created' ? 'Added and verified' : outcome.status === 'exists' ? 'Already there' : 'Failed'}
                />
                <Text size="small" weight={600} style={mono}>{outcome.nsp}</Text>
                <Text size="small" color="text-weak">VLAN {outcome.vlan_id}</Text>
              </Box>
              {outcome.detail && (
                <Text size="xsmall" color={outcome.status === 'failed' ? 'status-critical' : 'text-weak'}>
                  {outcome.detail}
                </Text>
              )}
            </Box>
          ))}
        </Box>
      )}
      <IscsiRemovalSet results={allResults} runId={runId} arrayName={result.array || undefined} />
      {onReadAgain && (
        <Box direction="row" gap="small" align="center" wrap>
          <Button size="small" busy={running} label="Read the array again" onClick={onReadAgain} />
          <Text size="small" color="text-weak">
            Re-read the array ports if you want to refresh the plan view or check remaining rows.
          </Text>
        </Box>
      )}
    </Box>
  );
}

interface IscsiVlanApplyViewProps {
  runId: string;
  plan: NonNullable<IscsiSection['plan']> | null;
  planHeld: boolean;
  events: RunEvent[];
  running: boolean;
  onReadAgain?: () => void;
}

/** Opt-in iSCSI VLAN direct apply panel rendered beneath the default copy-paste command set. */
export function IscsiVlanApplyView({
  runId,
  plan,
  planHeld,
  events,
  running,
  onReadAgain,
}: IscsiVlanApplyViewProps) {
  const [approvedForPlan, setApprovedForPlan] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const planId = plan?.plan_id || null;
  const creates = (plan?.actions ?? []).filter((a) => a.state === 'create');
  const conflicts = (plan?.actions ?? []).filter((a) => a.state === 'conflict').length;
  const blockers = (plan?.blockers ?? []).length;

  const applyEvents = events.filter((e) => isOf(e, 'ports.iscsi.applied', 'ports.iscsi.apply.failed'));
  const allApplyResults = applyEvents.flatMap((e) => (e.data?.result ? [e.data.result] : []));
  const matchingResult = planId
    ? [...applyEvents].reverse().find((e) => e.data?.result?.plan_id === planId)?.data?.result ?? null
    : null;
  const latestResult = matchingResult ?? applyEvents[applyEvents.length - 1]?.data?.result ?? null;

  const lastStartIdx = events.map((e) => e.event_type).lastIndexOf('ports.iscsi.apply.started');
  const progressLines = running && lastStartIdx >= 0
    ? events.slice(lastStartIdx + 1).filter((e) => e.event_type === 'phase.progress').map((e) => e.message)
    : [];

  const canApply = Boolean(plan && planHeld && planId && creates.length > 0 && conflicts === 0 && blockers === 0 && !matchingResult);
  const ticked = Boolean(planId && approvedForPlan === planId);

  if (!canApply && !latestResult && progressLines.length === 0) return null;

  const arrayName = plan?.array || latestResult?.array || 'the array';

  const submit = async () => {
    if (!planId || !ticked) return;
    setSubmitting(true);
    setError(null);
    try {
      await applyIscsiVlans(runId, planId);
    } catch (exc: unknown) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Surface
      title="Apply iSCSI VLANs directly (optional)"
      description={`Adds the listed VLAN-tagged iSCSI addresses on ${arrayName} without taking any port offline and without setting gateways (gateways remain in the separate change-window set). Records each removal line before writing and verifies each port on read-back.`}
    >
      <Box gap="small">
        {canApply && (
          <>
            <Box gap="xxsmall">
              {creates.map((a) => (
                <Text key={`${a.nsp}-${a.vlan_id}`} size="small">
                  <Text size="small" style={mono}>{a.nsp}</Text> · VLAN {a.vlan_id}: <Text size="small" style={mono}>{a.cli}</Text>
                </Text>
              ))}
            </Box>
            <CheckBox
              checked={ticked}
              disabled={running || submitting}
              label={<Text size="small">{iscsiApprovalLabel(arrayName)}</Text>}
              onChange={(e) => setApprovedForPlan(e.target.checked ? planId : null)}
            />
            {error && <InlineNotification tone="critical" title="Could not start iSCSI VLAN apply" message={error} />}
            <Box direction="row" gap="small" align="center" wrap>
              <Button
                primary
                label={running || submitting ? 'Applying iSCSI VLANs' : 'Apply iSCSI VLANs'}
                busy={running || submitting}
                disabled={!ticked || running || submitting}
                onClick={submit}
              />
              {!ticked && (
                <Text size="small" color="text-weak">
                  Tick the authorisation box above to enable direct apply, or paste the command lines above on the array&apos;s CLI instead.
                </Text>
              )}
            </Box>
          </>
        )}

        {progressLines.length > 0 && (
          <Box gap="xxsmall" background="background-contrast" round="xsmall" pad="small">
            {progressLines.map((line, i) => (
              <Text key={i} size="small">{line}</Text>
            ))}
          </Box>
        )}

        {latestResult && (
          <ApplyResultSummary
            result={latestResult}
            allResults={allApplyResults.length > 0 ? allApplyResults : [latestResult]}
            runId={runId}
            onReadAgain={onReadAgain}
            running={running}
          />
        )}
      </Box>
    </Surface>
  );
}
