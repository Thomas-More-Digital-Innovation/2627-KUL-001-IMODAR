import { json, request } from './http.ts';
import { uploadFile } from './upload.ts';
import type { components } from './schema';

type Schemas = components['schemas'];
export type AdminStudy = Schemas['AdminStudy'];
export type StudyImport = Schemas['StudyImportResponse'];
export type StudyManifest = Schemas['StudyManifest'];
export type FileEntry = Schemas['FileEntry'];
export type NewConcept = Schemas['NewConcept'];
export type ImporterInfo = Schemas['ImporterInfo'];
export type FilePreview = Schemas['FilePreview'];
export type ColumnPreview = Schemas['ColumnPreview'];
export type Concept = Schemas['Concept'];
export type DryRun = Schemas['DryRunResponse'];
export type UploadedFile = Schemas['UploadedFile'];
export type CreateStudyImport = Schemas['CreateStudyImportRequest'];
export type Suggestion = Schemas['SuggestionResponse'];
export type MappingNote = Schemas['MappingNote'];

async function call<T>(
  path: string,
  init: RequestInit = {},
  fetcher: typeof fetch = fetch,
): Promise<T> {
  const response = await request(`/api/admin/${path}`, 'The request failed.', init, fetcher);
  return response.status === 204 ? (undefined as T) : response.json();
}

/** Study import administration: drafts, uploads, mapping, dry runs and imports. */
export const studies = {
  list: (fetcher?: typeof fetch) => call<AdminStudy[]>('studies', {}, fetcher),
  importers: (fetcher?: typeof fetch) => call<ImporterInfo[]>('importers', {}, fetcher),
  get: (id: number, fetcher?: typeof fetch) =>
    call<StudyImport>(`study-imports/${id}`, {}, fetcher),
  create: (body: CreateStudyImport) => call<StudyImport>('study-imports', json(body)),
  discard: (id: number) => call<void>(`study-imports/${id}`, { method: 'DELETE' }),
  deleteStudy: (studyId: string) =>
    call<void>(`studies/${encodeURIComponent(studyId)}`, { method: 'DELETE' }),
  upload: (id: number, file: File, onprogress?: (fraction: number) => void) =>
    uploadFile<UploadedFile>(`/api/admin/study-imports/${id}/files`, file, onprogress),

  removeFile: (id: number, fileId: number) =>
    call<void>(`study-imports/${id}/files/${fileId}`, { method: 'DELETE' }),
  preview: (id: number, fileId: number, importer: string) =>
    call<FilePreview>(
      `study-imports/${id}/files/${fileId}/preview?importer=${encodeURIComponent(importer)}`,
    ),
  suggest: (id: number, fileId: number, importer: string, options: Record<string, unknown>) =>
    call<Suggestion>(
      `study-imports/${id}/files/${fileId}/suggest?importer=${encodeURIComponent(importer)}`,
      json({ options }),
    ),
  saveManifest: (id: number, manifest: StudyManifest) =>
    call<StudyImport>(`study-imports/${id}/manifest`, { ...json(manifest), method: 'PUT' }),
  dryRun: (id: number) => call<DryRun>(`study-imports/${id}/dry-run`, { method: 'POST' }),
  run: (id: number) => call<StudyImport>(`study-imports/${id}/run`, { method: 'POST' }),
  reopen: (id: number) => call<StudyImport>(`study-imports/${id}/reopen`, { method: 'POST' }),
  searchConcepts(q: string, domain?: string) {
    const query = new URLSearchParams({ q, limit: '20' });
    if (domain) query.set('domain', domain);
    return call<Concept[]>(`concepts?${query}`);
  },
  conceptsById(ids: number[]) {
    const query = new URLSearchParams(ids.map((id) => ['ids', String(id)]));
    return call<Concept[]>(`concepts?${query}`);
  },
};

/** Whether an import can still be changed; the backend enforces the same rule. */
export function isEditable(status: StudyImport['status']): boolean {
  return status === 'draft' || status === 'failed';
}
