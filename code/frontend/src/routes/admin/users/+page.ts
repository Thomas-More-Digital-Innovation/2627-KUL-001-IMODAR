import { access, type ManagedUser, type RoleLevel } from '#lib/api/access.ts';
import { messageOf } from '#lib/api/http.ts';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ fetch }) => {
  try {
    const [users, levels] = await Promise.all([access.users(fetch), access.roleLevels(fetch)]);
    return { users, levels, error: '' };
  } catch (failure) {
    return { users: [] as ManagedUser[], levels: [] as RoleLevel[], error: messageOf(failure) };
  }
};
