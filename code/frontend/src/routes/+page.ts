import { listStudies, type Study } from '#lib/api/client.ts';
import { messageOf } from '#lib/api/http.ts';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ fetch }) => {
  try {
    return { studies: await listStudies(fetch), studiesError: '' };
  } catch (failure) {
    // The overview only guides the question; asking still works without it.
    return { studies: [] as Study[], studiesError: messageOf(failure) };
  }
};
