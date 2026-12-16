import { expect, test, type Page, type Route } from '@playwright/test';
import { readFile } from 'node:fs/promises';
import { signIn } from './sign-in';
import type { AnalysisRequest, AnalysisResult, SavedAnalysisResponse } from '../src/lib/api/client';

const answer: AnalysisResult = {
  question: 'Compare CRP',
  status: 'ok',
  summary: 'Cases are higher.',
  elapsed_ms: 20,
  table: {
    columns: ['cohort', 'mean'],
    column_sources: [['omop.person.cohort_group'], []],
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

const date = '2026-01-01T00:00:00Z';
const saved: SavedAnalysisResponse = {
  id: 12,
  title: 'Compare CRP',
  created_at: date,
  updated_at: date,
  turns: [{ question: answer.question, created_at: date, result: answer }],
};

async function mockQuestions(page: Page, respond: (route: Route) => Promise<void>) {
  await page.route('**/api/analyses', (route) =>
    route.request().method() === 'POST' ? respond(route) : route.fallback(),
  );
}

test.beforeEach(async ({ page }) => {
  await signIn(page);
  await page.route('**/api/analyses', (route) =>
    route.request().method() === 'GET' ? route.fulfill({ json: [] }) : route.fallback(),
  );
});

test('asks a question, audits it and downloads the rows', async ({ page }) => {
  await mockQuestions(page, (route) =>
    route.fulfill({ json: { ...answer, analysis_id: saved.id } }),
  );
  await page.route('**/api/analyses/12', (route) => route.fulfill({ json: saved }));
  await page.goto('/');
  await page.getByLabel('Ask a question').fill('Compare CRP');
  await page.getByRole('button', { name: 'Submit question' }).click();
  await expect(page.getByText('Cases are higher.')).toBeVisible();
  await expect(page.getByRole('cell', { name: '16.42' })).toBeVisible();
  await expect(page.getByTestId('column-source')).toHaveText([
    'omop.person.cohort_group',
    'no source column',
  ]);
  await expect(page.getByLabel('Ask a question')).toHaveValue('');

  await page.getByText('Audit trail').click();
  await expect(page.getByText('SELECT 1')).toBeVisible();

  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Download CSV' }).click();
  expect(await readFile(await (await download).path(), 'utf8')).toBe('cohort,mean\r\nCase,16.42');

  await page.getByRole('button', { name: 'New analysis' }).click();
  await expect(page.getByText('Cases are higher.')).toBeHidden();
  await page
    .getByRole('navigation')
    .getByRole('button', { name: 'Compare CRP', exact: true })
    .click();
  await expect(page.getByText('Cases are higher.')).toBeVisible();
});

test('continues a saved analysis by ID', async ({ page }) => {
  const bodies: AnalysisRequest[] = [];
  await mockQuestions(page, (route) => {
    const body = route.request().postDataJSON();
    bodies.push(body);
    const clarify = body.question === 'Survival';
    return route.fulfill({
      json: clarify
        ? {
            ...answer,
            analysis_id: 21,
            question: body.question,
            status: 'clarify',
            summary: 'Which study?',
            table: null,
          }
        : {
            ...answer,
            analysis_id: body.analysis_id ?? 22,
            question: body.question,
            summary: `Answer to ${body.question}`,
          },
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
  expect(bodies.map((body) => body.analysis_id)).toEqual([null, 21]);

  await page.getByRole('button', { name: 'New analysis' }).click();
  await expect(box).toHaveAttribute('placeholder', 'Ask a question');
  await box.fill('Compare CRP');
  await box.press('Enter');
  await expect(page.getByText('Answer to Compare CRP')).toBeVisible();
  expect(bodies[2].analysis_id).toBeNull();
});

test('renders markdown without trusting it and sends thinking mode', async ({ page }) => {
  let think: unknown;
  await mockQuestions(page, (route) => {
    think = route.request().postDataJSON().think;
    const summary =
      '## Finding\n\n- **CRP** is `high`\n- second\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n' +
      '<img src=x onerror="window.hacked=1"> [click](javascript:alert(1))';
    return route.fulfill({ json: { ...answer, analysis_id: saved.id, table: null, summary } });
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
  await mockQuestions(page, (route) => {
    graphs = route.request().postDataJSON().graphs;
    const report = {
      items: [{ type: 'bar', title: 'CRP', rationale: 'Compares groups', png_base64: pixel }],
      rejected: [{ type: 'hist', title: 'Other', reason: 'needs numeric x' }],
      error: null,
    };
    return route.fulfill({ json: { ...answer, analysis_id: saved.id, graphs: report } });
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

test('grows the question box up to six lines, then scrolls', async ({ page }) => {
  await page.goto('/');
  const box = page.getByLabel('Ask a question');
  const size = () =>
    box.evaluate((el) => ({ height: el.clientHeight, scrolls: el.scrollHeight > el.clientHeight }));
  const lines = (n: number) => Array.from({ length: n }, (_, i) => `line ${i + 1}`).join('\n');
  await box.fill(lines(1));
  let previous = await size();
  for (const n of [2, 3, 4, 5, 6]) {
    await box.fill(lines(n));
    const current = await size();
    expect(current.height).toBeGreaterThan(previous.height);
    expect(current.scrolls).toBe(false);
    previous = current;
  }
  await box.fill(lines(9));
  expect(await size()).toEqual({ height: previous.height, scrolls: true });
});

test('keeps the question when the API is unavailable', async ({ page }) => {
  // Let the POST reach the proxy to exercise a backend outage.
  await page.goto('/');
  await page.getByLabel('Ask a question').fill('Compare CRP');
  await page.getByLabel('Ask a question').press('Enter');
  await expect(page.getByRole('alert')).toContainText('unavailable');
  await expect(page.getByLabel('Ask a question')).toHaveValue('Compare CRP');
});

test('opens a saved analysis and confirms deletion', async ({ page }) => {
  const { turns, ...summary } = saved;
  const detail: SavedAnalysisResponse = {
    ...summary,
    turns: [...turns, { question: 'Compare by age', created_at: date, result: null }],
  };
  let deleted = false;
  await page.route('**/api/analyses', (route) => route.fulfill({ json: deleted ? [] : [summary] }));
  await page.route('**/api/analyses/12', (route) => {
    if (route.request().method() === 'DELETE') {
      deleted = true;
      return route.fulfill({ status: 204 });
    }
    return route.fulfill({ json: detail });
  });

  await page.goto('/');
  const list = page.getByRole('navigation', { name: 'Recent analysis' });
  const item = list.getByRole('button', { name: saved.title, exact: true });
  await expect(item).toBeVisible();
  await item.click();
  await expect(item).toHaveAttribute('aria-current', 'true');
  await expect(page.getByText('Cases are higher.')).toBeVisible();
  await expect(page.getByText('Compare by age')).toBeVisible();
  await expect(page.getByRole('note')).toContainText('hidden because your access changed');

  const deleteButton = list.getByRole('button', { name: `Delete analysis ${saved.title}` });
  const dialog = page.getByRole('dialog', { name: 'Delete analysis' });
  await deleteButton.click();
  await expect(dialog).toContainText(saved.title);
  await dialog.getByRole('button', { name: 'Cancel' }).click();
  await expect(dialog).toBeHidden();
  await expect(item).toBeVisible();
  expect(deleted).toBe(false);

  await deleteButton.click();
  await dialog.getByRole('button', { name: 'Delete analysis' }).click();
  await expect(dialog).toBeHidden();
  await expect(item).toBeHidden();
  await expect(page.getByRole('heading', { name: 'New analysis' })).toBeVisible();
  await expect(page.getByText('Cases are higher.')).toBeHidden();
  expect(deleted).toBe(true);

  await page.reload();
  await expect(list).toBeVisible();
  await expect(page.getByText('Loading saved analyses…')).toBeHidden();
  await expect(item).toBeHidden();
});
