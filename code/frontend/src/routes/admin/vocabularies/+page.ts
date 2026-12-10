import { messageOf } from '#lib/api/http.ts';
import { vocabularies, type Vocabularies } from '#lib/api/vocabularies.ts';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ fetch }) => {
  try {
    return { overview: await vocabularies.list(fetch), error: '' };
  } catch (failure) {
    const empty: Vocabularies = { vocabularies: [], loads: [] };
    return { overview: empty, error: messageOf(failure) };
  }
};
