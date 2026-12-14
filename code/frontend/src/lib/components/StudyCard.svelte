<script lang="ts">
  import type { Study } from '#lib/api/client.ts';
  import { fileSize } from '#lib/format.ts';
  import Card from './Card.svelte';
  let { study }: { study: Study } = $props();
  const modalities = $derived(
    study.modalities
      .split(',')
      .map((m) => m.trim())
      .filter(Boolean),
  );
  // Unknown and access-restricted fields arrive as null and are left out.
  const facts = $derived(
    (
      [
        ['Target condition', study.target_condition],
        ['Design', study.protocol_type],
        ['Participants', study.n_participants],
        ['Cases', study.n_cases],
        ['Controls', study.n_controls],
      ] as const
    ).filter(([, value]) => value !== null && value !== ''),
  );
  const heading = $derived(`study-${study.study_id}`);
  const fileMeta = (file: Study['files'][number]) =>
    [file.asset_type, file.size_bytes === null ? null : fileSize(file.size_bytes)]
      .filter(Boolean)
      .join(' · ');
</script>

<Card
  as="article"
  class="grid gap-4 rounded-xl p-6 shadow-[0_1px_3px_#0000001a]"
  aria-labelledby={heading}
>
  <header class="flex flex-wrap items-baseline gap-x-3 gap-y-1">
    <h2 id={heading} class="text-[22px] text-ink">{study.study_name}</h2>
    {#if study.study_name !== study.study_id}
      <span class="text-[14px] text-muted">{study.study_id}</span>
    {/if}
  </header>
  {#if modalities.length}
    <ul class="flex flex-wrap gap-2" aria-label="Modalities">
      {#each modalities as modality (modality)}
        <li class="rounded-full bg-tint px-3 py-1 text-[13px] text-brand">{modality}</li>
      {/each}
    </ul>
  {/if}
  {#if study.description}
    <p class="leading-relaxed whitespace-pre-line text-body">{study.description}</p>
  {/if}
  {#if facts.length}
    <dl class="grid grid-cols-[repeat(auto-fill,minmax(150px,1fr))] gap-4">
      {#each facts as [label, value] (label)}
        <div>
          <dt class="text-[13px] font-bold text-[#637d85]">{label}</dt>
          <dd class="mt-1 text-ink">{value}</dd>
        </div>
      {/each}
    </dl>
  {/if}
  {#if study.files.length}
    <details>
      <summary class="cursor-pointer text-link">
        {study.files.length} data {study.files.length === 1 ? 'file' : 'files'}
      </summary>
      <ul class="mt-3 grid gap-2">
        {#each study.files as file, index (index)}
          <li
            class="flex flex-wrap justify-between gap-x-4 gap-y-1 rounded-lg border border-line px-4 py-2.5"
          >
            <span class="break-all">{file.file_name}</span>
            <span class="text-[13px] text-muted">{fileMeta(file)}</span>
          </li>
        {/each}
      </ul>
    </details>
  {/if}
</Card>
