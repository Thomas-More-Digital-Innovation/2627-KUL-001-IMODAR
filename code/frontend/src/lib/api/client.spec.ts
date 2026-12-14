import { describe, expect, it, vi } from 'vitest';
import { createAnalysis, deleteAnalysis, getAnalysis, listAnalyses } from './client';

describe('createAnalysis', () => {
  it('posts the question', async () => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(Response.json({ status: 'ok' }));
    await createAnalysis(
      { question: 'How many?', analysis_id: 12, think: true, graphs: true },
      fetcher,
    );
    expect(fetcher).toHaveBeenCalledWith(
      '/api/analyses',
      expect.objectContaining({
        method: 'POST',
        body: '{"question":"How many?","analysis_id":12,"think":true,"graphs":true}',
      }),
    );
  });

  it.each([
    [Response.json({ detail: 'Offline' }, { status: 503 }), 'Offline'],
    [Response.json({ detail: [{ msg: 'x' }] }, { status: 422 }), 'could not be completed'],
    [new Response('<html>', { status: 500 }), 'could not be completed'],
  ])('reports failures', async (response, message) => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(response);
    await expect(createAnalysis({ question: 'x', graphs: false }, fetcher)).rejects.toThrow(
      message,
    );
  });
});

describe('saved analyses', () => {
  const summary = {
    id: 12,
    title: 'How many?',
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
  };

  it('lists saved analyses', async () => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(Response.json([summary]));
    await expect(listAnalyses(fetcher)).resolves.toEqual([summary]);
    expect(fetcher).toHaveBeenCalledWith('/api/analyses', {});
  });

  it('loads a saved analysis', async () => {
    const detail = { ...summary, turns: [] };
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(Response.json(detail));
    await expect(getAnalysis(12, fetcher)).resolves.toEqual(detail);
    expect(fetcher).toHaveBeenCalledWith('/api/analyses/12', {});
  });

  it('deletes a saved analysis without reading a response body', async () => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(new Response(null, { status: 204 }));
    await expect(deleteAnalysis(12, fetcher)).resolves.toBeUndefined();
    expect(fetcher).toHaveBeenCalledWith('/api/analyses/12', { method: 'DELETE' });
  });
});
