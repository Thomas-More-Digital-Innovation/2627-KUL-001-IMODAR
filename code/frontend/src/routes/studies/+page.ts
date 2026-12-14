import { listStudies, type Study } from '#lib/api/client.ts';
import { messageOf } from '#lib/api/http.ts';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ fetch }) => {
  try {
    return { studies: await listStudies(fetch), error: '' };
  } catch (failure) {
    return { studies: [] as Study[], error: messageOf(failure) };
  }
};
