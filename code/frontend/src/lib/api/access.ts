import { adminCall as call, json } from './http.ts';
import type { components } from './schema';

type Schemas = components['schemas'];
export type Role = Schemas['Role'];
export type UserStatus = Schemas['UserStatus'];
export type ManagedUser = Schemas['ManagedUser'];
export type UpdateUser = Schemas['UpdateUserRequest'];
export type RoleLevel = Schemas['RoleLevel'];
export type RoleStudies = Schemas['RoleStudies'];
export type StudyField = Schemas['StudyField'];
export type StudyFields = Schemas['StudyFieldsResponse'];
export type FieldSetting = Schemas['FieldSetting'];

const study = (id: string) => `studies/${encodeURIComponent(id)}/fields`;

/** Role-based access administration: users, study grants, role levels and data visibility. */
export const access = {
  users: (fetcher?: typeof fetch) => call<ManagedUser[]>('users', {}, fetcher),
  updateUser: (id: number, body: UpdateUser) => call<ManagedUser>(`users/${id}`, json(body, 'PUT')),
  setStudies: (id: number, studyIds: string[]) =>
    call<ManagedUser>(`users/${id}/studies`, json({ study_ids: studyIds }, 'PUT')),
  roleLevels: (fetcher?: typeof fetch) => call<RoleLevel[]>('role-levels', {}, fetcher),
  setRoleLevels: (levels: RoleLevel[]) => call<RoleLevel[]>('role-levels', json({ levels }, 'PUT')),
  listRoleStudies: (fetcher?: typeof fetch) => call<RoleStudies[]>('role-studies', {}, fetcher),
  setRoleStudies: (role: Role, studyIds: string[]) =>
    call<RoleStudies>(
      `role-studies/${encodeURIComponent(role)}`,
      json({ study_ids: studyIds }, 'PUT'),
    ),
  fields: (studyId: string) => call<StudyFields>(study(studyId)),
  setFields: (studyId: string, fields: FieldSetting[]) =>
    call<StudyFields>(study(studyId), json({ fields }, 'PUT')),
};
