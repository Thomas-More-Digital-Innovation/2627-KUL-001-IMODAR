import type { Page, Route } from '@playwright/test';
import type {
  FieldSetting,
  ManagedUser,
  RoleLevel,
  RoleStudies,
  StudyField,
  UpdateUser,
} from '../src/lib/api/access';
import type { AdminStudy } from '../src/lib/api/studies';

const levels: RoleLevel[] = [
  { role: 'intern', level: 1 },
  { role: 'researcher', level: 3 },
  { role: 'admin', level: 6 },
];

function person(id: number, full_name: string, role: ManagedUser['role']): ManagedUser {
  const level = levels.find((entry) => entry.role === role)!.level;
  return {
    id,
    email: `${full_name.split(' ')[0].toLowerCase()}@example.com`,
    full_name,
    role,
    status: 'active',
    access_level: null,
    effective_level: level,
    study_ids: [],
    role_study_ids: [],
  };
}

const studies: AdminStudy[] = [
  ['IMO-901', 'Synthetic cohort A', 'imported'],
  ['IMO-902', 'Synthetic cohort B', 'imported'],
  ['IMO-903', 'Draft cohort', 'draft'],
].map(([study_id, study_name, status]) => ({
  study_id,
  study_name,
  status: status as AdminStudy['status'],
  n_participants: 12,
  modalities: 'clinical',
  import_id: null,
}));

function field(key: string, kind: StudyField['kind'], label: string, level: number): StudyField {
  return { key, kind, label, default_level: level, level: null };
}

/** Stateful fakes of the access endpoints; `sent` records every write body. */
export async function mockAccess(page: Page) {
  const users = [
    person(1, 'Ada Admin', 'admin'),
    person(2, 'Ian Intern', 'intern'),
    person(3, 'Rhea Researcher', 'researcher'),
  ];
  const roleStudies: RoleStudies[] = [
    { role: 'intern', study_ids: [] },
    { role: 'researcher', study_ids: [] },
  ];
  let fields = [
    field('column:omop.person.year_of_birth', 'column', 'Age', 1),
    field('column:omop.person.birth_datetime', 'column', 'Birth date', 3),
    field('concept:3004410', 'concept', 'CA-125', 2),
    field('modality:imaging', 'modality', 'Imaging', 4),
  ];
  const sent: Record<string, unknown[]> = {
    studies: [],
    roleStudies: [],
    fields: [],
    user: [],
  };
  const body = (route: Route) => route.request().postDataJSON();
  const segment = (route: Route) => new URL(route.request().url()).pathname.split('/')[4];
  const idOf = (route: Route) => Number(segment(route));
  const withRoleStudies = (user: ManagedUser): ManagedUser => ({
    ...user,
    role_study_ids: [...(roleStudies.find((entry) => entry.role === user.role)?.study_ids ?? [])],
  });

  await page.route('**/api/admin/studies', (route) => route.fulfill({ json: studies }));
  await page.route('**/api/admin/role-levels', (route) => route.fulfill({ json: levels }));
  await page.route('**/api/admin/role-studies', (route) => route.fulfill({ json: roleStudies }));
  await page.route('**/api/admin/role-studies/*', (route) => {
    const role = segment(route);
    const entry = roleStudies.find((item) => item.role === role)!;
    entry.study_ids = body(route).study_ids;
    sent.roleStudies.push(body(route));
    return route.fulfill({ json: entry });
  });
  await page.route('**/api/admin/users', (route) =>
    route.fulfill({ json: users.map(withRoleStudies) }),
  );
  await page.route('**/api/admin/users/*/studies', (route) => {
    const user = users.find((entry) => entry.id === idOf(route))!;
    user.study_ids = body(route).study_ids;
    sent.studies.push(body(route));
    return route.fulfill({ json: withRoleStudies(user) });
  });
  await page.route('**/api/admin/users/*', (route) => {
    const update: UpdateUser = body(route);
    sent.user.push(update);
    if (idOf(route) === 1 && update.role !== 'admin')
      return route.fulfill({ status: 409, json: { detail: 'Last admin' } });
    const user = users.find((entry) => entry.id === idOf(route))!;
    Object.assign(user, update);
    return route.fulfill({ json: withRoleStudies(user) });
  });
  await page.route('**/api/admin/studies/*/fields', (route) => {
    if (route.request().method() === 'PUT') {
      const changes: FieldSetting[] = body(route).fields;
      sent.fields.push(body(route));
      fields = fields.map((entry) => {
        const change = changes.find((setting) => setting.key === entry.key);
        return change ? { ...entry, level: change.level ?? null } : entry;
      });
    }
    return route.fulfill({ json: { study_id: 'IMO-901', fields } });
  });
  return sent;
}
