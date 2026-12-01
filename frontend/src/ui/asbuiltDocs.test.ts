import { describe, expect, it } from 'vitest';
import { asbuiltDocumentUrl, asbuiltDownloadUrl } from '../api';
import { asBuiltFromEvent, resolveAsBuiltDownloads } from './asbuiltDocs';

describe('asBuiltFromEvent', () => {
  it('defaults documents to [] for old-run payloads without documents', () => {
    const parsed = asBuiltFromEvent({
      serial: 'SGHD45FF0Y',
      name: 'array-a',
      customer: 'ACME',
      size: 40960,
      warnings: [],
    });
    expect(parsed).not.toBeNull();
    expect(parsed?.documents).toEqual([]);
  });

  it('keeps valid documents entries from new-run payloads', () => {
    const parsed = asBuiltFromEvent({
      serial: 'SGHD45FF0Y',
      name: 'array-a',
      customer: 'ACME',
      size: 61440,
      warnings: ['Check site'],
      documents: [
        { kind: 'initialisation', title: 'Initialisation As-Built', file_name: 'as-built-SGHD45FF0Y-initialisation.docx', size_bytes: 30720 },
        { kind: 'full', title: 'Full Deployment As-Built', file_name: 'as-built-SGHD45FF0Y-full.docx', size_bytes: 61440 },
      ],
    });
    expect(parsed?.documents).toHaveLength(2);
    expect(parsed?.documents?.[0].kind).toBe('initialisation');
  });
});

describe('resolveAsBuiltDownloads', () => {
  it('falls back to the single legacy Full URL when documents is empty', () => {
    const items = resolveAsBuiltDownloads('run-1', {
      serial: 'SGHD45FF0Y',
      name: 'array-a',
      customer: '',
      size: 51200,
      warnings: [],
      handover: null,
      documents: [],
    });
    expect(items).toEqual([
      {
        kind: 'full',
        title: 'As-built document',
        fileName: 'as-built-SGHD45FF0Y.docx',
        sizeKb: 50,
        url: asbuiltDownloadUrl('run-1'),
      },
    ]);
  });

  it('builds one per-kind download URL per generated document', () => {
    const items = resolveAsBuiltDownloads('run-2', {
      serial: 'SGHD45FF0Y',
      name: 'array-a',
      customer: '',
      size: 81920,
      warnings: [],
      handover: null,
      documents: [
        { kind: 'discovery_zoning', title: 'Discovery and Zoning As-Built', file_name: 'as-built-SGHD45FF0Y-discovery_zoning.docx', size_bytes: 40960 },
        { kind: 'full', title: 'Full Deployment As-Built', file_name: 'as-built-SGHD45FF0Y-full.docx', size_bytes: 81920 },
      ],
    });
    expect(items).toHaveLength(2);
    expect(items[0].url).toBe(asbuiltDocumentUrl('run-2', 'discovery_zoning'));
    expect(items[1].url).toBe(asbuiltDocumentUrl('run-2', 'full'));
    expect(items[0].sizeKb).toBe(40);
    expect(items[1].sizeKb).toBe(80);
  });
});
