import type { FieldSetting, ManagedUser, Role, RoleLevel, StudyField } from './api/access.ts';

export const roles: Role[] = ['intern', 'researcher', 'admin'];
/** Non-admin roles with configurable study grants; administrators always have every study. */
export const restrictedRoles = ['intern', 'researcher'] as const satisfies Role[];
export const accessLevels = [1, 2, 3, 4, 5, 6];

export const titleCase = (value: string) => value[0].toUpperCase() + value.slice(1);

export const toSetting = (field: StudyField): FieldSetting => ({
  key: field.key,
  level: field.level,
});

/** Splits a user's study grants into role-inherited studies and extra personal grants. */
export function splitUserStudies(user: Pick<ManagedUser, 'study_ids' | 'role_study_ids'>): {
  viaRole: string[];
  personal: string[];
} {
  const viaRole = [...user.role_study_ids];
  const roleSet = new Set(viaRole);
  const personal = user.study_ids.filter((id) => !roleSet.has(id));
  return { viaRole, personal };
}

export function sameIds(a: string[], b: string[]): boolean {
  const setA = new Set(a);
  const setB = new Set(b);
  return setA.size === setB.size && [...setA].every((id) => setB.has(id));
}

/** Roles that see a field: administrators always see it, others need at least the required level. */
export function visibleTo(
  setting: FieldSetting,
  defaultLevel: number,
  levels: RoleLevel[],
): Role[] {
  const required = setting.level ?? defaultLevel;
  return roles.filter((role) => {
    if (role === 'admin') return true;
    const level = levels.find((entry) => entry.role === role)?.level;
    return level !== undefined && level >= required;
  });
}

function sameSetting(a: FieldSetting, b: FieldSetting): boolean {
  return (a.level ?? null) === (b.level ?? null);
}

/** The edited settings that differ from what the server returned, so only those are saved. */
export function changedSettings(
  fields: StudyField[],
  drafts: Record<string, FieldSetting>,
): FieldSetting[] {
  return fields
    .map((field) => [toSetting(field), drafts[field.key]] as const)
    .filter(([original, draft]) => draft && !sameSetting(original, draft))
    .map(([, draft]) => draft);
}

const groups = [
  { kind: 'column', label: 'Columns' },
  { kind: 'concept', label: 'Concepts' },
  { kind: 'modality', label: 'Modalities' },
] as const;

/** Fields matching the search, grouped by kind in a fixed order; empty groups are left out. */
export function groupFields(fields: StudyField[], query: string) {
  const needle = query.trim().toLowerCase();
  const matches = fields.filter((field) =>
    `${field.label} ${field.key}`.toLowerCase().includes(needle),
  );
  return groups
    .map((group) => ({ ...group, fields: matches.filter((field) => field.kind === group.kind) }))
    .filter((group) => group.fields.length > 0);
}
