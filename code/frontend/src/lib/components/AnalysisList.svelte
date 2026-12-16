<script lang="ts">
  import X from '@lucide/svelte/icons/x';
  import { tick } from 'svelte';
  import { analyses } from '#lib/analyses.svelte.ts';
  import type { AnalysisSummary } from '#lib/api/client.ts';
  import Button from './Button.svelte';
  import Dialog from './Dialog.svelte';
  import Notice from './Notice.svelte';

  let {
    open: openAnalysis,
    highlight = true,
  }: { open: (id: number) => void; highlight?: boolean } = $props();
  let open = $state(false);
  let candidate = $state<AnalysisSummary | null>(null);
  let navigation: HTMLElement;

  function confirmDelete(item: AnalysisSummary) {
    candidate = item;
    analyses.removeError = null;
    open = true;
  }

  async function remove() {
    if (candidate && (await analyses.remove(candidate.id))) {
      open = false;
      await tick();
      navigation.focus();
    }
  }
</script>

<h2 class="mb-2.5 text-[26.5px]">Recent analysis</h2>
<nav
  bind:this={navigation}
  class="flex-1 overflow-y-auto"
  aria-label="Recent analysis"
  tabindex="-1"
>
  {#if analyses.loadingList}
    <p role="status" class="px-[17px] py-3">Loading saved analyses…</p>
  {/if}
  {#if analyses.listError}<Notice role="alert">{analyses.listError}</Notice>{/if}
  {#if !open && analyses.removeError}<Notice role="alert">{analyses.removeError}</Notice>{/if}
  {#each analyses.items as item (item.id)}
    <div
      class={[
        'flex items-center rounded-[17px]',
        highlight && item.id === analyses.activeId ? 'bg-white/12 text-white' : 'text-[#ecfeffcc]',
      ]}
    >
      <button
        class="min-h-[63px] min-w-0 flex-1 truncate rounded-[17px] px-[17px] py-3 text-left text-[20px] focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-white"
        aria-current={(highlight && item.id === analyses.activeId) || undefined}
        disabled={analyses.busy}
        onclick={() => openAnalysis(item.id)}
      >
        {item.title}
      </button>
      <button
        class="mr-2 grid size-11 shrink-0 place-items-center rounded-lg text-[22px] enabled:hover:bg-white/12 focus-visible:outline-2 focus-visible:outline-white disabled:opacity-50"
        aria-label={`Delete analysis ${item.title}`}
        disabled={analyses.writesDisabled}
        onclick={() => confirmDelete(item)}
      >
        <X class="size-5" aria-hidden="true" />
      </button>
    </div>
  {/each}
</nav>

<Dialog title="Delete analysis" bind:open>
  <p>Delete “{candidate?.title}” and its saved turns?</p>
  {#if analyses.removeError}<Notice role="alert">{analyses.removeError}</Notice>{/if}
  {#snippet actions()}
    <Button variant="danger" disabled={analyses.writesDisabled} onclick={remove}>
      {analyses.removing !== null ? 'Deleting…' : 'Delete analysis'}
    </Button>
  {/snippet}
</Dialog>
