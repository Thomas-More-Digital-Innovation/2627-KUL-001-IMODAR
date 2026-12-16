<script lang="ts">
  import { onMount } from 'svelte';
  import Plus from '@lucide/svelte/icons/plus';
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import { analyses } from '#lib/analyses.svelte.ts';
  import AnalysisList from './AnalysisList.svelte';
  const onStudies = $derived(page.url.pathname === '/studies');

  onMount(() => void analyses.load());

  // Analyses live on the workspace page, so opening one from elsewhere goes back there.
  async function open(id: number | null) {
    if (page.url.pathname !== '/') await goto('/');
    await analyses.select(id);
  }
</script>

<button
  class="flex min-h-[55px] items-center gap-2 rounded-lg bg-white px-[9px] text-left text-[23.7px] text-navy"
  disabled={analyses.busy}
  onclick={() => open(null)}
>
  <Plus class="size-6 shrink-0" aria-hidden="true" />New analysis
</button>
<a
  class={[
    'mt-3 mb-9 flex min-h-[55px] items-center rounded-lg border border-white/60 px-[9px] text-[23.7px] hover:bg-white/12',
    onStudies && 'bg-white/12',
  ]}
  href="/studies"
  aria-current={onStudies ? 'page' : undefined}
>
  All studies
</a>
<AnalysisList {open} highlight={!onStudies} />
