import { expect, test } from '@playwright/test';
import { signIn } from './sign-in';
import type { AnalysisResult, SavedAnalysisResponse, Study } from '../src/lib/api/client';

const studies: Study[] = [
  {
    study_id: 'IMO-001',
    study_name: 'Cytokine panel',
    target_condition: 'Ovarian cancer',
    protocol_type: 'case-control',
    description: 'Serum cytokines at baseline.\nMeasured by Luminex.',
    modalities: 'clinical, luminex',
    n_participants: 42,
    n_cases: 20,
    n_controls: 22,
    files: [
      { file_name: 'clinical.xlsx', asset_type: 'tabular', size_bytes: 2_500_000 },
      { file_name: 'scans.zip', asset_type: null, size_bytes: null },
    ],
  },
  {
    // As a user with restricted fields sees it: hidden values arrive as null.
    study_id: 'IMO-002',
    study_name: 'IMO-002',
    target_condition: null,
    protocol_type: null,
    description: null,
    modalities: '',
    n_participants: null,
    n_cases: null,
    n_controls: null,
    files: [],
  },
];

test.beforeEach(async ({ page }) => {
  await signIn(page);
  await page.route('**/api/analyses', (route) =>
    route.request().method() === 'GET' ? route.fulfill({ json: [] }) : route.fallback(),
  );
});

test('opens all studies from the sidebar with their metadata', async ({ page }) => {
  await page.route('**/api/studies', (route) => route.fulfill({ json: studies }));
  await page.goto('/');
  await page.getByRole('link', { name: 'All studies' }).click();
  await expect(page).toHaveURL('/studies');
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('All studies');
  await expect(page.getByRole('link', { name: 'All studies' })).toHaveAttribute(
    'aria-current',
    'page',
  );

  const first = page.getByRole('article', { name: 'Cytokine panel' });
  await expect(first).toContainText('IMO-001');
  await expect(first).toContainText('Serum cytokines at baseline.');
  await expect(first.getByRole('list', { name: 'Modalities' }).getByRole('listitem')).toHaveText([
    'clinical',
    'luminex',
  ]);
  for (const [label, value] of [
    ['Target condition', 'Ovarian cancer'],
    ['Design', 'case-control'],
    ['Participants', '42'],
    ['Cases', '20'],
    ['Controls', '22'],
  ]) {
    await expect(first.getByRole('definition').filter({ hasText: value })).toBeVisible();
    await expect(first.getByRole('term').filter({ hasText: label })).toBeVisible();
  }
  await first.getByText('2 data files').click();
  await expect(first.getByRole('listitem').filter({ hasText: 'clinical.xlsx' })).toContainText(
    'tabular · 2.5 MB',
  );
  await expect(first.getByRole('listitem').filter({ hasText: 'scans.zip' })).toBeVisible();

  const restricted = page.getByRole('article', { name: 'IMO-002' });
  await expect(restricted.getByRole('term')).toHaveCount(0);
  await expect(restricted.getByRole('list')).toHaveCount(0);

  await page.getByRole('button', { name: '+ New analysis' }).click();
  await expect(page).toHaveURL('/');
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('New analysis');
});

test('searches studies across their metadata', async ({ page }) => {
  await page.route('**/api/studies', (route) => route.fulfill({ json: studies }));
  await page.goto('/studies');
  await expect(page.getByRole('main').getByRole('status')).toHaveText('Showing 2 of 2 studies');
  await page.getByLabel('Search studies').fill('ovarian luminex');
  await expect(page.getByRole('article')).toHaveCount(1);
  await expect(page.getByRole('main').getByRole('status')).toHaveText('Showing 1 of 2 studies');
  await page.getByLabel('Search studies').fill('baseline imo-002');
  await expect(page.getByRole('article')).toHaveCount(0);
});

test('opens a recent analysis from the studies page', async ({ page }) => {
  const answer: AnalysisResult = {
    question: 'Compare CRP',
    status: 'ok',
    summary: 'Cases are higher.',
    elapsed_ms: 1,
    table: null,
    graphs: null,
    audit: { reasoning: '', data_sources: [], sql: '', entities: [], checks: [], attempts: 1 },
  };
  const date = '2026-01-01T00:00:00Z';
  const saved: SavedAnalysisResponse = {
    id: 12,
    title: 'Compare CRP',
    created_at: date,
    updated_at: date,
    turns: [{ question: answer.question, created_at: date, result: answer }],
  };
  await page.route('**/api/studies', (route) => route.fulfill({ json: studies }));
  await page.route('**/api/analyses', (route) =>
    route.fulfill({
      json: route.request().method() === 'POST' ? { ...answer, analysis_id: 12 } : [saved],
    }),
  );
  await page.route('**/api/analyses/12', (route) => route.fulfill({ json: saved }));
  await page.goto('/');
  await page.getByLabel('Ask a question').fill('Compare CRP');
  await page.getByLabel('Ask a question').press('Enter');
  await expect(page.getByText('Cases are higher.')).toBeVisible();
  await page.getByRole('link', { name: 'All studies' }).click();
  const recent = page
    .getByRole('navigation')
    .getByRole('button', { name: 'Compare CRP', exact: true });
  await expect(recent).not.toHaveAttribute('aria-current');
  await recent.click();
  await expect(page).toHaveURL('/');
  await expect(page.getByText('Cases are higher.')).toBeVisible();
});

test('says when the studies cannot be loaded or none are available', async ({ page }) => {
  // Not mocked: the real proxy answers with no backend behind it.
  await page.goto('/studies');
  await expect(page.getByRole('alert')).toContainText('unavailable');

  await page.route('**/api/studies', (route) => route.fulfill({ json: [] }));
  await page.reload();
  await expect(page.getByText('No studies with data are available to you yet.')).toBeVisible();
});
