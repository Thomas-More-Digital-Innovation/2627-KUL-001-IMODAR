import { expect, test, type Route } from '@playwright/test';
import { signIn } from './sign-in';
import type {
  AdminStudy,
  DryRun,
  FilePreview,
  ImporterInfo,
  StudyImport,
  StudyManifest,
  Suggestion,
} from '../src/lib/api/studies';

const importers: ImporterInfo[] = [
  {
    key: 'clinical_wide',
    label: 'Clinical sheet (one row per patient)',
    description: 'Synthetic',
    extensions: ['.xlsx'],
    suggests: true,
    options_schema: {
      $defs: {
        ColumnMapping: {
          properties: {
            target: { enum: ['ignore', 'measurement', 'person.gender'], type: 'string' },
          },
        },
      },
      properties: {
        sheet: {
          anyOf: [{ type: 'string' }, { type: 'null' }],
          default: null,
          title: 'Sheet',
          'x-widget': 'sheet',
        },
        id_column: { type: 'string', title: 'Id Column', 'x-widget': 'column' },
        columns: {
          type: 'object',
          title: 'Columns',
          additionalProperties: { $ref: '#/$defs/ColumnMapping' },
          'x-widget': 'column-mapping',
        },
      },
      required: ['id_column'],
    },
  },
];

const preview: FilePreview = {
  sheets: [
    {
      name: 'Patients',
      row_count: 2,
      columns: [
        { name: 'ID', distinct_count: 2, values: [] },
        { name: 'Score', distinct_count: 2, values: ['1', '2'] },
      ],
    },
  ],
  items: [],
};

const dryRun: DryRun = {
  counts: { 'omop.person': 2, 'omop.measurement': 2 },
  errors: 0,
  warnings: 1,
  log: [{ file_name: 'clinical.xlsx', level: 'WARN', message: "source column 'X' not mapped" }],
};

function draft(manifest: Partial<StudyManifest> = {}): StudyImport {
  return {
    id: 7,
    study_id: 'IMO-950',
    status: 'draft',
    manifest: {
      study_id: 'IMO-950',
      study_name: 'Synthetic study',
      modalities: [],
      files: [],
      new_concepts: [],
      ...manifest,
    },
    files: [],
    summary: null,
    error: null,
    created_at: '2026-01-01T00:00:00Z',
    finished_at: null,
    in_warehouse: false,
  };
}

test.beforeEach(({ page }) => signIn(page));

test('admin imports a study from upload to dry run to import', async ({ page }) => {
  let current = draft();
  const listed: AdminStudy[] = [
    {
      study_id: 'IMO-001',
      study_name: 'Existing',
      n_participants: 80,
      modalities: 'clinical',
      status: 'imported',
      import_id: null,
    },
  ];
  await page.route('**/api/admin/studies', (route) => route.fulfill({ json: listed }));
  await page.route('**/api/admin/importers', (route) => route.fulfill({ json: importers }));
  await page.route('**/api/admin/study-imports', (route) =>
    route.fulfill({ status: 201, json: current }),
  );
  await page.route('**/api/admin/study-imports/7', (route) => route.fulfill({ json: current }));
  await page.route('**/api/admin/study-imports/7/files', (route) => {
    const file = {
      id: 3,
      file_name: 'clinical.xlsx',
      size_bytes: 2048,
      sha256: 'a'.repeat(64),
      uploaded_at: '2026-01-01T00:00:00Z',
    };
    current = { ...current, files: [file] };
    return route.fulfill({ status: 201, json: file });
  });
  await page.route('**/api/admin/study-imports/7/files/3/preview**', (route) =>
    route.fulfill({ json: preview }),
  );
  let saved: StudyManifest | undefined;
  await page.route('**/api/admin/study-imports/7/manifest', (route: Route) => {
    saved = route.request().postDataJSON();
    current = { ...current, manifest: saved! };
    return route.fulfill({ json: current });
  });
  await page.route('**/api/admin/study-imports/7/dry-run', (route) =>
    route.fulfill({ json: dryRun }),
  );
  await page.route('**/api/admin/study-imports/7/run', (route) => {
    current = {
      ...current,
      status: 'succeeded',
      in_warehouse: true,
      summary: { ...dryRun, terminology_indexed: true },
    };
    return route.fulfill({ status: 202, json: { ...current, status: 'queued' } });
  });

  await page.goto('/admin/studies');
  await expect(page.getByRole('cell', { name: /Existing/ })).toBeVisible();
  await page.getByRole('button', { name: 'Import study' }).click();
  const dialog = page.getByRole('dialog', { name: 'Import study' });
  await dialog.getByLabel('Study ID').fill('IMO-950');
  await dialog.getByLabel('Study name').fill('Synthetic study');
  await dialog.getByRole('button', { name: 'Create import' }).click();

  await expect(page.getByRole('heading', { name: 'Import IMO-950' })).toBeVisible();
  const chooser = page.waitForEvent('filechooser');
  await page.getByRole('button', { name: 'Upload files' }).click();
  await (
    await chooser
  ).setFiles({
    name: 'clinical.xlsx',
    mimeType: 'application/octet-stream',
    buffer: Buffer.from('x'),
  });
  await expect(page.getByText('2 kB')).toBeVisible();

  await page
    .getByRole('combobox', { name: 'File', exact: true })
    .selectOption({ label: 'clinical.xlsx' });
  await page.getByRole('combobox', { name: /^Read as/ }).selectOption('clinical_wide');
  await page.getByRole('button', { name: 'Add mapping' }).click();
  await page.getByRole('combobox', { name: /^Id Column/ }).selectOption('ID');
  await page.getByRole('combobox', { name: /^Maps to/ }).selectOption('person.gender');
  await expect(page.getByRole('button', { name: 'Run dry run' })).toBeDisabled();
  await page.getByRole('button', { name: 'Save mapping' }).click();
  await expect(page.getByText('Unsaved changes')).toBeHidden();
  await expect(page.getByText('Something went wrong')).toBeHidden();
  expect(saved?.files?.[0]).toMatchObject({
    file_id: 3,
    importer: 'clinical_wide',
    options: { id_column: 'ID', columns: { Score: { target: 'person.gender' } } },
  });

  await expect(page.getByRole('button', { name: 'Import study' })).toBeDisabled();
  await page.getByRole('button', { name: 'Run dry run' }).click();
  await expect(page.getByText('0 errors')).toBeVisible();
  await page.getByRole('button', { name: 'Import study' }).click();
  await expect(page.getByText('The study was imported and can be queried now.')).toBeVisible();
});

test('dry-run errors say where they are and lead to the column', async ({ page }) => {
  const current = draft({
    files: [{ file_id: 3, importer: 'clinical_wide', options: { id_column: 'ID' } }],
  });
  await page.route('**/api/admin/importers', (route) => route.fulfill({ json: importers }));
  await page.route('**/api/admin/study-imports/7', (route) => route.fulfill({ json: current }));
  await page.route('**/api/admin/study-imports/7/files/3/preview**', (route) =>
    route.fulfill({ json: preview }),
  );
  await page.route('**/api/admin/study-imports/7/dry-run', (route) =>
    route.fulfill({
      json: {
        ...dryRun,
        errors: 1,
        log: [
          {
            file_name: 'clinical.xlsx',
            level: 'ERROR',
            message: "diagnosis 'Onbekend' unmapped -> no condition row",
            entry: 0,
            option: 'columns',
            item: 'Score',
          },
        ],
      },
    }),
  );
  await page.goto('/admin/studies/7');
  await page.getByRole('button', { name: 'Run dry run' }).click();

  const errors = page.getByRole('alert').filter({ hasText: 'blocks the import' });
  await expect(errors).toContainText('1 error blocks the import');
  await expect(errors).toContainText(
    'clinical.xlsx (Clinical sheet (one row per patient)) › Score',
  );
  await expect(page.getByRole('list', { name: 'Errors in Score' })).toContainText('Onbekend');
  await errors.getByRole('button', { name: 'Show in mapping' }).click();
  await expect(page.locator('#mapping-0-columns-Score')).toBeFocused();
  await expect(page.getByRole('button', { name: 'Import study' })).toBeDisabled();
});

test('a dry run that cannot start explains why in the check step', async ({ page }) => {
  const current = draft({
    files: [{ file_id: 3, importer: 'clinical_wide', options: { id_column: 'ID' } }],
  });
  await page.route('**/api/admin/importers', (route) => route.fulfill({ json: importers }));
  await page.route('**/api/admin/study-imports/7', (route) => route.fulfill({ json: current }));
  await page.route('**/api/admin/study-imports/7/files/3/preview**', (route) =>
    route.fulfill({ json: preview }),
  );
  await page.route('**/api/admin/study-imports/7/dry-run', (route) =>
    route.fulfill({ status: 409, json: { detail: 'Study IMO-950 already exists.' } }),
  );
  await page.goto('/admin/studies/7');
  await page.getByRole('button', { name: 'Run dry run' }).click();
  await expect(
    page.getByText('The dry run could not start: Study IMO-950 already exists.'),
  ).toBeVisible();
});

test('a study missing from the warehouse is restored as a draft', async ({ page }) => {
  let current: StudyImport = {
    ...draft({ files: [{ file_id: 3, importer: 'clinical_wide', options: { id_column: 'ID' } }] }),
    status: 'succeeded',
    summary: { ...dryRun, terminology_indexed: true },
  };
  const listed: AdminStudy[] = [
    {
      study_id: 'IMO-950',
      study_name: 'Synthetic study',
      n_participants: null,
      modalities: '',
      status: 'missing',
      import_id: 7,
    },
  ];
  await page.route('**/api/admin/studies', (route) => route.fulfill({ json: listed }));
  await page.route('**/api/admin/importers', (route) => route.fulfill({ json: importers }));
  await page.route('**/api/admin/study-imports/7', (route) => route.fulfill({ json: current }));
  await page.route('**/api/admin/study-imports/7/files/3/preview**', (route) =>
    route.fulfill({ json: preview }),
  );
  await page.route('**/api/admin/study-imports/7/reopen', (route) => {
    current = { ...current, status: 'draft', summary: null };
    return route.fulfill({ json: current });
  });

  await page.goto('/admin/studies');
  await expect(page.getByRole('row', { name: /IMO-950/ }).getByText('Missing')).toBeVisible();
  await page.getByRole('link', { name: 'Restore' }).click();
  await expect(page.getByText('no longer in the warehouse')).toBeVisible();
  await page.getByRole('button', { name: 'Restore import' }).click();
  await expect(page.getByText('no longer in the warehouse')).toBeHidden();
  await expect(page.getByRole('button', { name: 'Run dry run' })).toBeEnabled();
});

test('admin deletes a study after confirming', async ({ page }) => {
  let listed: AdminStudy[] = [
    {
      study_id: 'IMO-001',
      study_name: 'Existing',
      n_participants: 80,
      modalities: 'clinical',
      status: 'imported',
      import_id: null,
    },
  ];
  let deleted = '';
  await page.route('**/api/admin/studies', (route) => route.fulfill({ json: listed }));
  let finish = () => {};
  await page.route('**/api/admin/studies/*', async (route) => {
    deleted = route.request().url().split('/').pop() ?? '';
    await new Promise<void>((resolve) => (finish = resolve));
    listed = [];
    return route.fulfill({ status: 204 });
  });
  await page.goto('/admin/studies');
  await page.getByRole('button', { name: 'Delete IMO-001' }).click();
  const dialog = page.getByRole('dialog', { name: 'Delete IMO-001?' });
  await expect(dialog).toContainText('cannot be undone');
  await dialog.getByRole('button', { name: 'Delete study' }).click();
  await expect(dialog.getByRole('status')).toContainText('Deleting IMO-001');
  await expect(dialog.getByRole('button', { name: 'Deleting…' })).toBeDisabled();
  await expect(page.getByRole('cell', { name: 'Deleting' })).toBeVisible();
  finish();
  await expect(dialog).toBeHidden();
  await expect(page.getByText('Study IMO-001 was deleted.')).toBeVisible();
  await expect(page.getByText('Showing 0 of 0 studies')).toBeVisible();
  expect(deleted).toBe('IMO-001');
});

test('suggest mapping pre-fills columns with explained concepts', async ({ page }) => {
  const current = draft({
    files: [{ file_id: 3, importer: 'clinical_wide', options: { id_column: 'ID' } }],
  });
  await page.route('**/api/admin/importers', (route) => route.fulfill({ json: importers }));
  await page.route('**/api/admin/study-imports/7', (route) => route.fulfill({ json: current }));
  await page.route('**/api/admin/study-imports/7/files/3/preview**', (route) =>
    route.fulfill({ json: preview }),
  );
  const crp = {
    concept_id: 3000001,
    concept_name: 'Synthetic C reactive protein',
    domain_id: 'Measurement',
    vocabulary_id: 'LOINC',
    concept_code: 'X-1',
    score: 0.9,
  };
  const suggestion: Suggestion = {
    options: {
      id_column: 'ID',
      columns: { Score: { target: 'measurement', concept_id: 3000001 } },
    },
    notes: {
      Score: {
        confidence: 0.9,
        source: 'llm',
        reason: 'Score is a lab value.',
        alternatives: [
          crp,
          { ...crp, concept_id: 3000002, concept_name: 'Other test', score: 0.5 },
        ],
      },
    },
  };
  await page.route('**/api/admin/study-imports/7/files/3/suggest**', (route) =>
    route.fulfill({ json: suggestion }),
  );

  await page.goto('/admin/studies/7');
  await page.getByRole('button', { name: 'Suggest mapping' }).click();
  await expect(page.getByText('Suggested · 90%')).toBeVisible();
  await expect(page.getByText('From model review: Score is a lab value.')).toBeVisible();
  await expect(page.getByText('Selected: Synthetic C reactive protein')).toBeVisible();
  await expect(page.getByText('Unsaved changes')).toBeVisible();
  await page.getByRole('combobox', { name: 'Concept for Score' }).focus();
  await expect(page.getByRole('option', { name: /Other test/ })).toBeVisible();
});
