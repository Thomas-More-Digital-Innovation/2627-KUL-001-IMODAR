import { SvelteDate } from 'svelte/reactivity';
import {
  createAnalysis,
  deleteAnalysis,
  getAnalysis,
  listAnalyses,
  type AnalysisSummary,
  type SavedAnalysisResponse,
  type SavedTurn,
} from './api/client';
import { ApiError } from './api/http';

const api = { createAnalysis, deleteAnalysis, getAnalysis, listAnalyses };

function errorMessage(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback;
}

/** Manages the workspace view of the user's server-side analyses. */
export class Analyses {
  items = $state<AnalysisSummary[]>([]);
  active = $state<SavedAnalysisResponse | null>(null);
  activeId = $derived(this.active?.id ?? null);
  loadingList = $state(false);
  loadingDetail = $state(false);
  pending = $state<string | null>(null);
  removing = $state<number | null>(null);
  think = $state(false);
  graphs = $state(false);
  error = $state<string | null>(null);
  listError = $state<string | null>(null);
  removeError = $state<string | null>(null);
  busy = $derived(this.pending !== null || this.removing !== null);
  writesDisabled = $derived(this.busy || this.loadingDetail || this.loadingList);
  #selection = 0;

  constructor(private readonly requests: typeof api = api) {}

  /** Fetches the saved analysis list in server order. */
  async load(): Promise<void> {
    if (this.loadingList || this.busy) return;
    this.loadingList = true;
    this.listError = null;
    try {
      this.items = await this.requests.listAnalyses();
    } catch (error) {
      this.listError = errorMessage(error, 'Could not load saved analyses.');
    } finally {
      this.loadingList = false;
    }
  }

  /** Opens a saved analysis, or starts a blank one when given null. */
  async select(id: number | null): Promise<void> {
    if (this.busy) return;
    const selection = ++this.#selection;
    this.error = null;
    this.loadingDetail = id !== null;
    if (id === null) {
      this.active = null;
      return;
    }

    try {
      const detail = await this.requests.getAnalysis(id);
      if (selection === this.#selection) this.active = detail;
    } catch (error) {
      if (selection === this.#selection) {
        this.error = errorMessage(error, 'Could not open the saved analysis.');
      }
    } finally {
      if (selection === this.#selection) this.loadingDetail = false;
    }
  }

  /** Runs a new question or appends a follow-up to the active analysis. */
  async ask(raw: string): Promise<boolean> {
    const question = raw.trim();
    if (!question || this.writesDisabled) return false;
    const previous = this.active;
    this.pending = question;
    this.error = null;
    try {
      const { analysis_id: id, ...result } = await this.requests.createAnalysis({
        question,
        analysis_id: this.activeId,
        think: this.think,
        graphs: this.graphs,
      });
      // POST returns the result and ID but has no server timestamps for this turn.
      const now = new SvelteDate().toISOString();
      const summary: AnalysisSummary = {
        id,
        title: previous?.title ?? result.question,
        created_at: previous?.created_at ?? now,
        updated_at: now,
      };
      const turn: SavedTurn = { question: result.question, created_at: now, result };
      this.active = { ...summary, turns: [...(previous?.turns ?? []), turn] };
      this.items = [summary, ...this.items.filter((item) => item.id !== id)];
      return true;
    } catch (error) {
      if (previous && error instanceof ApiError && error.status === 404) {
        this.#discard(previous.id);
      }
      this.error = errorMessage(error, 'The analysis could not be completed.');
      return false;
    } finally {
      this.pending = null;
    }
  }

  /** Deletes an analysis before discarding it from the workspace. */
  async remove(id: number): Promise<boolean> {
    if (this.writesDisabled) return false;
    this.removing = id;
    this.removeError = null;
    try {
      await this.requests.deleteAnalysis(id);
      this.#discard(id);
      return true;
    } catch (error) {
      this.removeError = errorMessage(error, 'Could not delete the saved analysis.');
      return false;
    } finally {
      this.removing = null;
    }
  }

  #discard(id: number): void {
    this.items = this.items.filter((item) => item.id !== id);
    if (this.activeId === id) {
      this.active = null;
      this.error = null;
    }
  }
}

export const analyses = new Analyses();
