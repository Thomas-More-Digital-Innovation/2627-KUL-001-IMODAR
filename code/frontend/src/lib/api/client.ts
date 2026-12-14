import { json, request } from './http.ts';
import type { components } from './schema';

type Schemas = components['schemas'];
export type AnalysisRequest = Schemas['AnalysisRequest'];
export type AnalysisResponse = Schemas['AnalysisResponse'];
export type AnalysisResult = Schemas['AnalysisResult'];
export type AnalysisSummary = Schemas['AnalysisSummary'];
export type GraphReport = Schemas['GraphReport'];
export type ResultTable = Schemas['ResultTable'];
export type SavedAnalysisResponse = Schemas['SavedAnalysisResponse'];
export type SavedTurn = Schemas['SavedTurn'];
export type Study = Schemas['Study'];

/** Runs a question through the audited analysis pipeline. */
export async function createAnalysis(
  body: AnalysisRequest,
  fetcher: typeof fetch = fetch,
): Promise<AnalysisResponse> {
  const fallback = 'The analysis could not be completed.';
  return (await request('/api/analyses', fallback, json(body), fetcher)).json();
}

/** Lists the user's saved analyses with the most recently updated first. */
export async function listAnalyses(fetcher: typeof fetch = fetch): Promise<AnalysisSummary[]> {
  return (await request('/api/analyses', 'Could not load saved analyses.', {}, fetcher)).json();
}

/** Loads a saved analysis and its turns under the user's current access. */
export async function getAnalysis(
  id: number,
  fetcher: typeof fetch = fetch,
): Promise<SavedAnalysisResponse> {
  return (
    await request(`/api/analyses/${id}`, 'Could not open the saved analysis.', {}, fetcher)
  ).json();
}

/** Deletes a saved analysis and its turns. */
export async function deleteAnalysis(id: number, fetcher: typeof fetch = fetch): Promise<void> {
  await request(
    `/api/analyses/${id}`,
    'Could not delete the saved analysis.',
    { method: 'DELETE' },
    fetcher,
  );
}

/** Lists the studies with queryable data, with the metadata and files the signed-in user may see. */
export async function listStudies(fetcher: typeof fetch = fetch): Promise<Study[]> {
  return (await request('/api/studies', 'The studies could not be loaded.', {}, fetcher)).json();
}
