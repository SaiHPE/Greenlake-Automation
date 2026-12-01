import type { IscsiVlanApplyResult } from '../api';

/** Format the opt-in approval sentence naming the target array. */
export function iscsiApprovalLabel(arrayName: string): string {
  return `I have reviewed this plan and authorise adding these VLAN-tagged iSCSI addresses on ${arrayName || 'the array'}.`;
}

/** Merge iSCSI VLAN removal commands across one or more apply results, newest apply first,
 *  preserving reverse (last-added-first) order and deduplicating repeated lines. */
export function mergedIscsiRemovals(results: IscsiVlanApplyResult[]): string[] {
  const out: string[] = [];
  [...results].reverse().forEach((res) => {
    (res.removals ?? []).forEach((line) => {
      if (line && !out.includes(line)) out.push(line);
    });
  });
  return out;
}

/** Plain-text downloadable iSCSI VLAN removal command set. */
export function iscsiRemovalText(results: IscsiVlanApplyResult[], runId: string, arrayName?: string): string {
  const lines = mergedIscsiRemovals(results);
  const target = arrayName || results[results.length - 1]?.array || 'the array';
  return [
    `# iSCSI VLAN removal command set for ${target} (run ${runId.slice(0, 8)}) — ${new Date().toISOString()}`,
    '# Removing an interface ends every iSCSI session on it. Check `showhost -d` first.',
    '# Review before pasting. The tool never runs removal commands.',
    '',
    ...lines,
    '',
  ].join('\n');
}
