import { json, request } from './http.ts';
import type { components } from './schema';

type Schemas = components['schemas'];
export type AnalysisResponse = Schemas['AnalysisResponse'];
export type GraphReport = Schemas['GraphReport'];
export type PreviousTurn = Schemas['PreviousTurn'];
export type ResultTable = Schemas['ResultTable'];
export type Study = Schemas['Study'];

/** Runs a question through the audited analysis pipeline. */
export async function createAnalysis(
  body: Schemas['AnalysisRequest'],
  fetcher: typeof fetch = fetch,
): Promise<AnalysisResponse> {
  const fallback = 'The analysis could not be completed.';
  return (await request('/api/analyses', fallback, json(body), fetcher)).json();
}

/** Lists the studies with queryable data that the signed-in user may read. */
export async function listStudies(fetcher: typeof fetch = fetch): Promise<Study[]> {
  return (await request('/api/studies', 'The studies could not be loaded.', {}, fetcher)).json();
}
