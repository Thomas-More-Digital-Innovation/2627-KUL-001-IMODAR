<script lang="ts">
  import type { AdminStudy } from '#lib/api/studies.ts';

  let {
    studies,
    granted = $bindable(),
    disabled = false,
    locked = new Set<string>(),
    lockedNote = '',
    overlapNote = '',
    allLocked = false,
    searchLabel = 'Search studies',
  }: {
    studies: AdminStudy[];
    granted: string[];
    disabled?: boolean;
    /** Shown checked and disabled, e.g. studies a user already gets through their role. */
    locked?: Set<string>;
    lockedNote?: string;
    /** Muted note appended when a locked study is also present in `granted`. */
    overlapNote?: string;
    allLocked?: boolean;
    searchLabel?: string;
  } = $props();
  let search = $state('');
  const visible = $derived(
    studies.filter((study) =>
      `${study.study_id} ${study.study_name} ${study.modalities}`
        .toLowerCase()
        .includes(search.trim().toLowerCase()),
    ),
  );

  // Not bind:group: it rebuilds the array from rendered checkboxes, dropping studies hidden by the search.
  function toggle(id: string, checked: boolean) {
    if (allLocked || locked.has(id)) return;
    granted = checked
      ? granted.includes(id)
        ? granted
        : [...granted, id]
      : granted.filter((item) => item !== id);
  }
</script>

<input
  class="h-11 rounded-lg border border-[#cacaca] bg-white px-3.5"
  type="search"
  aria-label={searchLabel}
  placeholder="Search studies"
  bind:value={search}
/>
<div class="grid max-h-[50vh] min-h-0 content-start gap-2 overflow-y-auto pr-1">
  {#each visible as study (study.study_id)}
    {@const isLocked = allLocked || locked.has(study.study_id)}
    {@const isOverlap =
      !allLocked && locked.has(study.study_id) && granted.includes(study.study_id)}
    <label
      class={[
        'flex min-h-[74px] items-center gap-4 rounded-xl border border-[#e1e9ea] p-4',
        isLocked && !allLocked && 'bg-surface/60',
      ]}
    >
      {#if isLocked}
        <input type="checkbox" class="cursor-not-allowed opacity-55" checked disabled />
      {:else}
        <input
          type="checkbox"
          checked={granted.includes(study.study_id)}
          onchange={(event) => toggle(study.study_id, event.currentTarget.checked)}
          {disabled}
        />
      {/if}
      <span>
        {study.study_name}
        {#if isLocked && !allLocked && lockedNote}
          <small class="ml-2 text-[12px] font-normal text-muted">{lockedNote}</small>
        {/if}
        {#if isOverlap && overlapNote}
          {#if lockedNote}
            <span class="ml-1.5 text-[12px] text-muted" aria-hidden="true">·</span>
          {/if}
          <small class={[lockedNote ? 'ml-1.5' : 'ml-2', 'text-[12px] font-normal text-muted']}>
            {overlapNote}
          </small>
        {/if}
        <small class="mt-1 block text-[12px] text-muted">
          {study.study_id} · {study.n_participants} participants · {study.modalities}
        </small>
      </span>
    </label>
  {:else}
    <p class="text-muted">{studies.length ? 'No studies match.' : 'No imported studies yet.'}</p>
  {/each}
</div>
