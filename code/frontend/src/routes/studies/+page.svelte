<script lang="ts">
  import FilterBar from '#lib/components/FilterBar.svelte';
  import Notice from '#lib/components/Notice.svelte';
  import StudyCard from '#lib/components/StudyCard.svelte';
  import Workspace from '#lib/components/Workspace.svelte';
  import { filterStudies } from '#lib/study-filter.ts';
  import type { PageProps } from './$types';
  let { data }: PageProps = $props();
  let query = $state('');
  const visible = $derived(filterStudies(data.studies, query));
</script>

<Workspace title="All studies">
  <div class="flex-1 overflow-y-auto px-[25px] py-8">
    <div class="mx-auto grid max-w-[1000px] gap-5">
      {#if data.error}
        <Notice role="alert">{data.error}</Notice>
      {:else if !data.studies.length}
        <p class="text-body">No studies with data are available to you yet.</p>
      {:else}
        <FilterBar>
          <input
            type="search"
            aria-label="Search studies"
            placeholder="Search by name, condition, modality or description"
            bind:value={query}
          />
        </FilterBar>
        <p role="status" class="text-[14px] text-body">
          Showing {visible.length} of {data.studies.length} studies
        </p>
        {#each visible as study (study.study_id)}<StudyCard {study} />{/each}
      {/if}
    </div>
  </div>
</Workspace>
