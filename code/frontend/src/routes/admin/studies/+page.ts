import { messageOf } from '#lib/api/http.ts';
import { studies, type AdminStudy } from '#lib/api/studies.ts';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ fetch }) => {
  try {
    return { studies: await studies.list(fetch), error: '' };
  } catch (failure) {
    return { studies: [] as AdminStudy[], error: messageOf(failure) };
  }
};
