import { error } from '@sveltejs/kit';
import { ApiError } from '#lib/api/http.ts';
import { studies } from '#lib/api/studies.ts';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ fetch, params }) => {
  const id = Number(params.id);
  if (!Number.isInteger(id)) error(404, 'Import not found.');
  try {
    const [studyImport, importers] = await Promise.all([
      studies.get(id, fetch),
      studies.importers(fetch),
    ]);
    return { studyImport, importers };
  } catch (failure) {
    if (failure instanceof ApiError) error(failure.status, failure.message);
    throw failure;
  }
};
