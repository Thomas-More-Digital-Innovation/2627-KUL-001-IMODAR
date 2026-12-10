import { expect, test } from '@playwright/test';
import { signIn } from './sign-in';
import type { Vocabularies, VocabularyLoad } from '../src/lib/api/vocabularies';

const queued: VocabularyLoad = {
  id: 4,
  file_name: 'vocabulary_download_v5.zip',
  size_bytes: 1024,
  status: 'queued',
  summary: null,
  error: null,
  created_at: '2026-01-01T00:00:00Z',
  finished_at: null,
};

test.beforeEach(({ page }) => signIn(page));

test('admin uploads an Athena download and sees it loaded', async ({ page }) => {
  let overview: Vocabularies = {
    vocabularies: [{ vocabulary_id: 'IMO_LOCAL', version: null, concepts: 85 }],
    loads: [],
  };
  await page.route('**/api/admin/vocabularies', (route) =>
    route.request().method() === 'POST'
      ? route.fulfill({ status: 202, json: queued })
      : route.fulfill({ json: overview }),
  );
  await page.route('**/api/admin/vocabularies/loads/4', (route) => {
    const done: VocabularyLoad = {
      ...queued,
      status: 'succeeded',
      summary: {
        vocabularies: { LOINC: 'v2' },
        concepts: 12345,
        synonyms: 1,
        ancestors: 1,
        relationships: 1,
        remapped: 3,
        terminology_indexed: true,
      },
    };
    overview = {
      vocabularies: [
        { vocabulary_id: 'LOINC', version: 'v2', concepts: 12345 },
        ...overview.vocabularies,
      ],
      loads: [done],
    };
    return route.fulfill({ json: done });
  });

  await page.goto('/admin/users');
  await page.getByRole('link', { name: 'Vocabularies' }).click();
  await expect(page.getByRole('cell', { name: 'IMO_LOCAL' })).toBeVisible();

  const chooser = page.waitForEvent('filechooser');
  await page.getByRole('button', { name: 'Upload Athena zip' }).click();
  await (
    await chooser
  ).setFiles({
    name: 'vocabulary_download_v5.zip',
    mimeType: 'application/zip',
    buffer: Buffer.from('PK'),
  });
  await expect(page.getByText(/Loading vocabulary_download_v5.zip/)).toBeVisible();
  await expect(page.getByText('Loaded 12,345 concepts from 1 vocabularies.')).toBeVisible({
    timeout: 10_000,
  });
  await expect(page.getByRole('cell', { name: 'LOINC' })).toBeVisible();
});
