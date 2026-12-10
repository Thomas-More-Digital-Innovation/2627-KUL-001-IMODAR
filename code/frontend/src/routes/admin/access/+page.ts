import { access, type ManagedUser, type RoleLevel, type RoleStudies } from '#lib/api/access.ts';
import { messageOf } from '#lib/api/http.ts';
import { studies, type AdminStudy } from '#lib/api/studies.ts';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ fetch }) => {
  try {
    const [users, levels, roleStudies, all] = await Promise.all([
      access.users(fetch),
      access.roleLevels(fetch),
      access.listRoleStudies(fetch),
      studies.list(fetch),
    ]);
    return {
      users,
      levels,
      roleStudies,
      studies: all.filter((study) => study.status === 'imported'),
      error: '',
    };
  } catch (failure) {
    return {
      users: [] as ManagedUser[],
      levels: [] as RoleLevel[],
      roleStudies: [] as RoleStudies[],
      studies: [] as AdminStudy[],
      error: messageOf(failure),
    };
  }
};
