<script lang="ts">
  import LoaderCircle from '@lucide/svelte/icons/loader-circle';
  import { untrack } from 'svelte';
  import { invalidateAll } from '$app/navigation';
  import { messageOf } from '#lib/api/http.ts';
  import { vocabularies, type VocabularyLoad } from '#lib/api/vocabularies.ts';
  import Badge from '#lib/components/Badge.svelte';
  import Card from '#lib/components/Card.svelte';
  import DataTable from '#lib/components/DataTable.svelte';
  import FileDrop from '#lib/components/FileDrop.svelte';
  import Notice from '#lib/components/Notice.svelte';
  import PageHead from '#lib/components/PageHead.svelte';
  import type { PageProps } from './$types';

  let { data }: PageProps = $props();
  const recommended =
    'SNOMED, LOINC, UCUM, Gender, Race, Ethnicity, OMOP Extension, Cancer Modifier, HGNC, NCIt, ICDO3';
  let uploading = $state(false);
  let progress = $state('');
  let error = $state('');
  // A load still running when the page opens is followed too.
  let active = $state<VocabularyLoad | null>(
    untrack(
      () =>
        data.overview.loads.find((load) => load.status === 'queued' || load.status === 'running') ??
        null,
    ),
  );
  const running = $derived(active?.status === 'queued' || active?.status === 'running');
  const label = (status: string) => status[0].toUpperCase() + status.slice(1);
  const count = (value: number) => value.toLocaleString('en');

  async function upload([file]: File[]) {
    uploading = true;
    error = '';
    progress = `Uploading ${file.name}…`;
    try {
      active = await vocabularies.upload(file, (fraction) => {
        progress = `Uploading ${file.name}… ${Math.round(fraction * 100)}%`;
      });
    } catch (failure) {
      error = messageOf(failure);
    } finally {
      uploading = false;
      progress = '';
    }
  }

  $effect(() => {
    if (!running || !active) return;
    const id = active.id;
    const timer = setInterval(async () => {
      try {
        active = await vocabularies.load(id);
        if (active.status !== 'queued' && active.status !== 'running') await invalidateAll();
      } catch (failure) {
        error = messageOf(failure);
      }
    }, 3000);
    return () => clearInterval(timer);
  });
</script>

<PageHead title="Vocabularies" />
{#if data.error}<Notice role="alert">{data.error}</Notice>{/if}

<Card class="grid gap-4 rounded-xl p-6">
  <h2 class="text-[20px] font-bold">Load standard vocabularies</h2>
  <ol class="grid list-decimal gap-1 pl-5 text-[14px]">
    <li>
      Sign in at <a class="font-semibold text-brand underline" href="https://athena.ohdsi.org">
        athena.ohdsi.org
      </a> (free account) and open Download.
    </li>
    <li>Select at least: {recommended}.</li>
    <li>Download the zip when Athena emails the link, and upload it here unchanged.</li>
  </ol>
  <p class="text-[13px] text-[#637d85]">
    Loading replaces earlier releases of the same vocabularies and can take several minutes. Never
    commit vocabulary files to the repository; some vocabularies are licensed.
  </p>
  <FileDrop
    label="Upload Athena zip"
    accept=".zip"
    hint="One .zip from athena.ohdsi.org, up to a few GB."
    disabled={running}
    busy={uploading}
    {progress}
    onfiles={upload}
  />
  {#if error}<Notice role="alert">{error}</Notice>{/if}
  {#if active}
    {#if running}
      <p role="status" class="flex items-center gap-2 text-[14px] font-semibold">
        <LoaderCircle class="size-4 shrink-0 animate-spin text-action" aria-hidden="true" />
        Loading {active.file_name}… this page updates by itself.
      </p>
    {:else if active.status === 'succeeded' && active.summary}
      <Notice role="status" tone="success">
        Loaded {count(active.summary.concepts)} concepts from {Object.keys(
          active.summary.vocabularies,
        ).length} vocabularies.
        {#if active.summary.remapped}{active.summary.remapped} earlier concepts were merged or renumbered.{/if}
      </Notice>
      {#if active.summary.terminology_indexed === false}
        <Notice role="alert">
          The search index could not be rebuilt; mapping suggestions may be incomplete.
        </Notice>
      {/if}
    {:else if active.status === 'failed'}
      <Notice role="alert">{active.error}</Notice>
    {/if}
  {/if}
</Card>

<DataTable
  selectable={false}
  columns={['Vocabulary', 'Release', 'Concepts']}
  summary={`${data.overview.vocabularies.length} vocabularies in the warehouse`}
>
  {#each data.overview.vocabularies as vocabulary (vocabulary.vocabulary_id)}
    <tr>
      <td>{vocabulary.vocabulary_id}</td>
      <td>{vocabulary.version ?? '—'}</td>
      <td>{count(vocabulary.concepts)}</td>
    </tr>
  {/each}
</DataTable>

{#if data.overview.loads.length}
  <DataTable
    selectable={false}
    columns={['Upload', 'Status', 'Started', 'Result']}
    summary="Latest loads"
  >
    {#each data.overview.loads as load (load.id)}
      <tr>
        <td>{load.file_name}</td>
        <td><Badge status={label(load.status)} /></td>
        <td>{new Date(load.created_at).toLocaleString('en-GB')}</td>
        <td>
          {#if load.summary}{count(load.summary.concepts)} concepts{:else}{load.error ?? '—'}{/if}
        </td>
      </tr>
    {/each}
  </DataTable>
{/if}
