import { expect, test } from '@playwright/test';
import { readFile } from 'node:fs/promises';
import { signIn } from './sign-in';
import type { AnalysisResponse, Study } from '../src/lib/api/client';

const answer: AnalysisResponse = {
  question: 'Compare CRP',
  status: 'ok',
  summary: 'Cases are higher.',
  elapsed_ms: 20,
  table: {
    columns: ['cohort', 'mean'],
    rows: [['Case', 16.42]],
    row_count: 1,
    truncated: false,
    elapsed_ms: 2,
  },
  graphs: null,
  audit: {
    reasoning: 'Average per cohort',
    data_sources: ['omop.measurement'],
    sql: 'SELECT 1',
    entities: [],
    checks: [{ name: 'syntax', passed: true, detail: 'one SELECT' }],
    attempts: 1,
  },
};

test.beforeEach(({ page }) => signIn(page));

test('asks a question, audits it and downloads the rows', async ({ page }) => {
  await page.route('**/api/analyses', (route) => route.fulfill({ json: answer }));
  await page.goto('/');
  await page.getByLabel('Ask a question').fill('Compare CRP');
  await page.getByRole('button', { name: 'Submit question' }).click();
  await expect(page.getByText('Cases are higher.')).toBeVisible();
  await expect(page.getByRole('cell', { name: '16.42' })).toBeVisible();
  await expect(page.getByLabel('Ask a question')).toHaveValue('');

  await page.getByText('Audit trail').click();
  await expect(page.getByText('SELECT 1')).toBeVisible();

  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Download CSV' }).click();
  expect(await readFile(await (await download).path(), 'utf8')).toBe('cohort,mean\r\nCase,16.42');

  await page.getByRole('button', { name: '+ New analysis' }).click();
  await expect(page.getByText('Cases are higher.')).toBeHidden();
  await page.getByRole('navigation').getByRole('button', { name: 'Compare CRP' }).click();
  await expect(page.getByText('Cases are higher.')).toBeVisible();
});

test('asks follow-ups with the earlier turns as context', async ({ page }) => {
  const bodies: { question: string; history: { question: string; sql: string }[] }[] = [];
  await page.route('**/api/analyses', (route) => {
    const body = route.request().postDataJSON();
    bodies.push(body);
    const clarify = body.question === 'Survival';
    return route.fulfill({
      json: clarify
        ? {
            ...answer,
            question: body.question,
            status: 'clarify',
            summary: 'Which study?',
            table: null,
          }
        : { ...answer, question: body.question, summary: `Answer to ${body.question}` },
    });
  });
  await page.goto('/');
  const box = page.getByLabel('Ask a question');
  await box.fill('Survival');
  await box.press('Enter');
  await expect(page.getByText('Which study?')).toBeVisible();
  await expect(box).toHaveAttribute('placeholder', 'Answer the clarification');

  await box.fill('Study A');
  await box.press('Enter');
  await expect(page.getByText('Answer to Study A')).toBeVisible();
  await expect(box).toHaveAttribute('placeholder', 'Ask a follow-up question');
  expect(bodies.map((body) => body.history.map((turn) => turn.question))).toEqual([
    [],
    ['Survival'],
  ]);

  await page.getByRole('button', { name: '+ New analysis' }).click();
  await expect(box).toHaveAttribute('placeholder', 'Ask a question');
  await box.fill('Compare CRP');
  await box.press('Enter');
  await expect(page.getByText('Answer to Compare CRP')).toBeVisible();
  expect(bodies[2].history).toEqual([]);
});

test('renders markdown without trusting it and sends thinking mode', async ({ page }) => {
  let think: unknown;
  await page.route('**/api/analyses', (route) => {
    think = route.request().postDataJSON().think;
    const summary =
      '## Finding\n\n- **CRP** is `high`\n- second\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n' +
      '<img src=x onerror="window.hacked=1"> [click](javascript:alert(1))';
    return route.fulfill({ json: { ...answer, table: null, summary } });
  });
  await page.goto('/');
  const toggle = page.getByRole('button', { name: 'Thinking' });
  await toggle.click();
  await expect(toggle).toHaveAttribute('aria-pressed', 'true');
  await page.getByLabel('Ask a question').fill('Compare CRP');
  await page.getByRole('button', { name: 'Submit question' }).click();
  const summary = page.getByTestId('summary');
  await expect(summary.getByRole('heading', { name: 'Finding' })).toBeVisible();
  await expect(summary.getByRole('listitem')).toHaveCount(2);
  await expect(summary.locator('strong')).toHaveText('CRP');
  await expect(summary.getByRole('cell', { name: '2' })).toBeVisible();
  await expect(summary.locator('img, a')).toHaveCount(0);
  await expect(summary).toContainText('<img src=x');
  expect(think).toBe(true);
});

test('requests graphs and shows them with rejected suggestions', async ({ page }) => {
  const pixel =
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==';
  let graphs: unknown;
  await page.route('**/api/analyses', (route) => {
    graphs = route.request().postDataJSON().graphs;
    const report = {
      items: [{ type: 'bar', title: 'CRP', rationale: 'Compares groups', png_base64: pixel }],
      rejected: [{ type: 'hist', title: 'Other', reason: 'needs numeric x' }],
      error: null,
    };
    return route.fulfill({ json: { ...answer, graphs: report } });
  });
  await page.goto('/');
  await page.getByRole('button', { name: 'Graphs' }).click();
  await page.getByLabel('Ask a question').fill('Compare CRP');
  await page.getByRole('button', { name: 'Submit question' }).click();
  await expect(page.getByRole('img', { name: 'CRP. Compares groups' })).toBeVisible();
  expect(graphs).toBe(true);
  await page.getByText('Rejected suggestions').click();
  await expect(page.getByText('needs numeric x')).toBeVisible();
  const download = page.waitForEvent('download');
  await page.getByRole('link', { name: 'Download PNG' }).click();
  expect((await download).suggestedFilename()).toBe('graph-1.png');
});

test('keeps the question when the API is unavailable', async ({ page }) => {
  // Not mocked: exercises the real proxy with no backend behind it.
  await page.goto('/');
  await page.getByLabel('Ask a question').fill('Compare CRP');
  await page.getByLabel('Ask a question').press('Enter');
  await expect(page.getByRole('alert')).toContainText('unavailable');
  await expect(page.getByLabel('Ask a question')).toHaveValue('Compare CRP');
});

test('shows the studies the user can query until an analysis starts', async ({ page }) => {
  const studies: Study[] = [
    {
      study_id: 'IMO-001',
      study_name: 'Cytokine panel',
      n_participants: 42,
      modalities: 'luminex',
    },
    { study_id: 'IMO-003', study_name: 'Ovarian cohort', n_participants: 120, modalities: '' },
  ];
  await page.route('**/api/studies', (route) => route.fulfill({ json: studies }));
  await page.route('**/api/analyses', (route) => route.fulfill({ json: answer }));
  await page.goto('/');
  const overview = page.getByRole('region', { name: 'Studies you can query' });
  await expect(overview.getByRole('row')).toHaveCount(3);
  await expect(
    overview.getByRole('row', { name: /Cytokine panel\s*IMO-001 42 luminex/ }),
  ).toBeVisible();
  await expect(overview.getByRole('row', { name: /Ovarian cohort\s*IMO-003 120 —/ })).toBeVisible();
  await expect(overview).toContainText('2 studies');

  await page.getByLabel('Ask a question').fill('Compare CRP');
  await page.getByRole('button', { name: 'Submit question' }).click();
  await expect(page.getByText('Cases are higher.')).toBeVisible();
  await expect(overview).toBeHidden();
  await page.getByRole('button', { name: '+ New analysis' }).click();
  await expect(overview).toBeVisible();
});

test('says when no studies are available', async ({ page }) => {
  await page.route('**/api/studies', (route) => route.fulfill({ json: [] }));
  await page.goto('/');
  await expect(page.getByText('No studies with data are available to you yet.')).toBeVisible();
});

test('still accepts questions when the study overview fails', async ({ page }) => {
  // Not mocked: the overview reports the proxy's error without blocking the question box.
  await page.goto('/');
  await expect(page.getByRole('note')).toContainText('The study overview is unavailable');
  await expect(page.getByRole('alert')).toHaveCount(0);
  await expect(page.getByLabel('Ask a question')).toBeEnabled();
});
