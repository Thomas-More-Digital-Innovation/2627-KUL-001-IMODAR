import { describe, expect, it, vi } from 'vitest';
import { Analyses } from './analyses.svelte';
import type {
  AnalysisResponse,
  SavedAnalysisResponse,
  createAnalysis,
  deleteAnalysis,
  getAnalysis,
  listAnalyses,
} from './api/client';
import { ApiError } from './api/http';

const date = '2026-01-01T00:00:00.000Z';

function answer(question: string, analysis_id = 42): AnalysisResponse {
  return {
    question,
    analysis_id,
    status: 'ok',
    summary: `about ${question}`,
    elapsed_ms: 10,
    graphs: null,
    table: null,
    audit: {
      sql: 'SELECT 1',
      reasoning: '',
      data_sources: [],
      entities: [],
      checks: [],
      attempts: 1,
    },
  };
}

function saved(id: number, title: string): SavedAnalysisResponse {
  return {
    id,
    title,
    created_at: date,
    updated_at: date,
    turns: [{ question: title, created_at: date, result: null }],
  };
}

function setup() {
  const { turns, ...summary } = saved(7, 'Saved question');
  const list = vi.fn<typeof listAnalyses>().mockResolvedValue([summary]);
  const get = vi.fn<typeof getAnalysis>().mockResolvedValue({ ...summary, turns });
  const run = vi
    .fn<typeof createAnalysis>()
    .mockImplementation(async ({ question, analysis_id }) => answer(question, analysis_id ?? 42));
  const remove = vi.fn<typeof deleteAnalysis>().mockResolvedValue(undefined);
  const store = new Analyses({
    createAnalysis: run,
    deleteAnalysis: remove,
    getAnalysis: get,
    listAnalyses: list,
  });
  return { store, list, get, run, remove, summary };
}

describe('Analyses', () => {
  it('creates an analysis with the returned ID and adds it to the front of the list', async () => {
    const { run, store, summary } = setup();
    await store.load();

    expect(await store.ask('  first  ')).toBe(true);
    expect(run).toHaveBeenCalledWith({
      question: 'first',
      analysis_id: null,
      think: false,
      graphs: false,
    });
    expect(store.activeId).toBe(42);
    expect(store.active?.turns).toMatchObject([{ question: 'first', result: { status: 'ok' } }]);
    expect(store.items).toMatchObject([{ id: 42, title: 'first' }, summary]);
  });

  it('sends the active ID and toggles and moves the updated analysis to the top', async () => {
    const { run, store } = setup();
    await store.load();
    await store.ask('new');
    await store.select(7);
    store.think = true;
    store.graphs = true;

    expect(await store.ask('follow-up')).toBe(true);
    expect(run).toHaveBeenLastCalledWith({
      question: 'follow-up',
      analysis_id: 7,
      think: true,
      graphs: true,
    });
    expect(store.items.map((item) => item.id)).toEqual([7, 42]);
    expect(store.items[0]).toMatchObject({ title: 'Saved question', created_at: date });
    expect(store.items[0].updated_at).not.toBe(date);
    expect(store.active?.turns.map((turn) => turn.question)).toEqual([
      'Saved question',
      'follow-up',
    ]);
  });

  it('loads the list and then fetches the selected detail including withheld turns', async () => {
    const { store, list, get, summary } = setup();
    await store.load();
    expect(list).toHaveBeenCalledOnce();
    expect(store.items).toEqual([summary]);
    expect(store.active).toBeNull();

    await store.select(7);
    expect(get).toHaveBeenCalledWith(7);
    expect(store.active).toEqual(saved(7, 'Saved question'));
  });

  it('ignores a stale detail response after selecting another analysis', async () => {
    const { store, get } = setup();
    const waiting = Promise.withResolvers<SavedAnalysisResponse>();
    get.mockReturnValueOnce(waiting.promise);
    const first = store.select(1);
    expect(store.loadingDetail).toBe(true);

    await store.select(7);
    waiting.resolve(saved(1, 'Slow question'));
    await first;

    expect(store.activeId).toBe(7);
    expect(store.loadingDetail).toBe(false);
  });

  it('ignores a stale detail error after selecting a new analysis', async () => {
    const { store, get } = setup();
    const waiting = Promise.withResolvers<SavedAnalysisResponse>();
    get.mockReturnValueOnce(waiting.promise);
    const first = store.select(7);

    await store.select(null);
    waiting.reject(new Error('Offline'));
    await first;

    expect(store.activeId).toBeNull();
    expect(store.error).toBeNull();
    expect(store.loadingDetail).toBe(false);
  });

  it('keeps the active analysis visible until its deletion succeeds', async () => {
    const { store, remove } = setup();
    const waiting = Promise.withResolvers<void>();
    remove.mockReturnValueOnce(waiting.promise);
    await store.load();
    await store.select(7);

    const deletion = store.remove(7);
    expect(remove).toHaveBeenCalledWith(7);
    expect(store.removing).toBe(7);
    expect(store.activeId).toBe(7);
    expect(store.items).toHaveLength(1);

    waiting.resolve();
    expect(await deletion).toBe(true);
    expect(store.activeId).toBeNull();
    expect(store.items).toEqual([]);
  });

  it('preserves the active analysis when deleting another item', async () => {
    const { store } = setup();
    await store.load();
    await store.ask('new');
    expect(await store.remove(7)).toBe(true);
    expect(store.activeId).toBe(42);
    expect(store.items.map((item) => item.id)).toEqual([42]);
  });

  it('discards a missing analysis when a follow-up returns 404', async () => {
    const { store, run } = setup();
    await store.load();
    await store.select(7);
    run.mockRejectedValueOnce(new ApiError(404, 'Analysis not found.'));

    expect(await store.ask('follow-up')).toBe(false);
    expect(store.items).toEqual([]);
    expect(store.active).toBeNull();
    expect(store.error).toBe('Analysis not found.');
    expect(store.pending).toBeNull();
  });

  it('preserves the saved state on other failures', async () => {
    const { store, get, run, list, remove, summary } = setup();
    await store.load();
    await store.select(7);

    const offline = new Error('Offline');
    list.mockRejectedValueOnce(offline);
    get.mockRejectedValueOnce(offline);
    run.mockRejectedValueOnce(offline);
    remove.mockRejectedValueOnce(offline);
    await store.load();
    expect(store.listError).toBe('Offline');
    await store.select(8);
    expect(store.error).toBe('Offline');
    expect(await store.ask('follow-up')).toBe(false);
    expect(store.error).toBe('Offline');
    expect(await store.remove(7)).toBe(false);
    expect(store.removeError).toBe('Offline');
    expect(store.items).toEqual([summary]);
    expect(store.active).toEqual(saved(7, 'Saved question'));
    expect(store.pending).toBeNull();
    expect(store.removing).toBeNull();
  });

  it('ignores blank and concurrent questions', async () => {
    const { run, store } = setup();
    await store.ask(' ');
    const first = store.ask('a');
    await store.ask('b');
    await first;
    expect(run).toHaveBeenCalledOnce();
  });
});
