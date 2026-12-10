import { request } from './http.ts';
import type { components } from './schema';
import { uploadFile } from './upload.ts';

type Schemas = components['schemas'];
export type Vocabularies = Schemas['VocabulariesResponse'];
export type VocabularyLoad = Schemas['VocabularyLoadResponse'];

const base = '/api/admin/vocabularies';

/** OHDSI Athena vocabulary loads. */
export const vocabularies = {
  async list(fetcher: typeof fetch = fetch): Promise<Vocabularies> {
    return (await request(base, 'The vocabularies are unavailable.', {}, fetcher)).json();
  },
  upload: (file: File, onprogress?: (fraction: number) => void) =>
    uploadFile<VocabularyLoad>(base, file, onprogress),
  async load(id: number): Promise<VocabularyLoad> {
    return (await request(`${base}/loads/${id}`, 'The load is unavailable.')).json();
  },
};
