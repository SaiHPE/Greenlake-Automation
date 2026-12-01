import { AsBuiltDocument, AsBuiltResult, asbuiltDocumentUrl, asbuiltDownloadUrl } from '../api';

export interface AsBuiltDownloadItem {
  kind: string;
  title: string;
  fileName: string;
  sizeKb: number;
  url: string;
}

const kb = (bytes: number) => Math.max(1, Math.round(bytes / 1024));

/** Parse an `asbuilt.generated` event payload, keeping compatibility with older runs without `documents`. */
export function asBuiltFromEvent(data: Partial<AsBuiltResult> | undefined): AsBuiltResult | null {
  if (!data || typeof data.size !== 'number' || !Array.isArray(data.warnings)) return null;
  const rawDocs = Array.isArray(data.documents) ? data.documents : [];
  const documents: AsBuiltDocument[] = rawDocs.filter(
    (d): d is AsBuiltDocument =>
      !!d &&
      typeof d.kind === 'string' &&
      typeof d.title === 'string' &&
      typeof d.file_name === 'string' &&
      typeof d.size_bytes === 'number',
  );
  return {
    serial: typeof data.serial === 'string' ? data.serial : '',
    name: typeof data.name === 'string' ? data.name : '',
    customer: typeof data.customer === 'string' ? data.customer : '',
    size: data.size,
    warnings: data.warnings.map(String),
    handover: data.handover ?? null,
    documents,
  };
}

/** Resolve download entries for a run's as-built result; older runs without `documents` fall back to the single Full URL. */
export function resolveAsBuiltDownloads(runId: string, result: AsBuiltResult): AsBuiltDownloadItem[] {
  if (result.documents && result.documents.length > 0) {
    return result.documents.map((d) => ({
      kind: d.kind,
      title: d.title,
      fileName: d.file_name,
      sizeKb: kb(d.size_bytes),
      url: asbuiltDocumentUrl(runId, d.kind),
    }));
  }
  return [
    {
      kind: 'full',
      title: 'As-built document',
      fileName: `as-built-${result.serial || 'array'}.docx`,
      sizeKb: kb(result.size),
      url: asbuiltDownloadUrl(runId),
    },
  ];
}
