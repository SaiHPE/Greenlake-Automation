import { describe, expect, it } from 'vitest';
import type { IscsiVlanApplyResult } from '../api';
import { iscsiApprovalLabel, iscsiRemovalText, mergedIscsiRemovals } from './iscsiVlanApplyHelpers';

const makeResult = (overrides: Partial<IscsiVlanApplyResult> = {}): IscsiVlanApplyResult => ({
  plan_id: 'plan-1',
  array: 'rack13-ARCUS',
  outcomes: [],
  removals: [],
  error: null,
  ...overrides,
});

describe('iscsiApprovalLabel', () => {
  it('names the array when provided and falls back cleanly when empty', () => {
    expect(iscsiApprovalLabel('rack13-ARCUS')).toBe(
      'I have reviewed this plan and authorise adding these VLAN-tagged iSCSI addresses on rack13-ARCUS.',
    );
    expect(iscsiApprovalLabel('')).toBe(
      'I have reviewed this plan and authorise adding these VLAN-tagged iSCSI addresses on the array.',
    );
  });
});

describe('mergedIscsiRemovals', () => {
  it('merges newest apply first and deduplicates lines without losing order', () => {
    const first = makeResult({
      removals: [
        'controliscsiport delete -vlan 120 -f 1:4:1',
        'controliscsiport delete -vlan 120 -f 0:4:1',
      ],
    });
    const second = makeResult({
      plan_id: 'plan-2',
      removals: [
        'controliscsiport delete -vlan 130 -f 0:4:2',
        'controliscsiport delete -vlan 120 -f 1:4:1',
      ],
    });
    expect(mergedIscsiRemovals([first, second])).toEqual([
      'controliscsiport delete -vlan 130 -f 0:4:2',
      'controliscsiport delete -vlan 120 -f 1:4:1',
      'controliscsiport delete -vlan 120 -f 0:4:1',
    ]);
  });
});

describe('iscsiRemovalText', () => {
  it('includes the session warning header and all merged delete lines', () => {
    const res = makeResult({
      removals: ['controliscsiport delete -vlan 2999 -f 0:4:2'],
    });
    const text = iscsiRemovalText([res], 'abcdef1234567890');
    expect(text).toContain('rack13-ARCUS');
    expect(text).toContain('showhost -d');
    expect(text).toContain('controliscsiport delete -vlan 2999 -f 0:4:2');
  });
});
