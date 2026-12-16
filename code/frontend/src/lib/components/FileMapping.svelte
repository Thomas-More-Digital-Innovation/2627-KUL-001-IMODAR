<script lang="ts">
  import LoaderCircle from '@lucide/svelte/icons/loader-circle';
  import { messageOf } from '#lib/api/http.ts';
  import {
    studies,
    type FileEntry,
    type FilePreview,
    type ImporterInfo,
    type MappingNote,
    type NewConcept,
    type UploadedFile,
  } from '#lib/api/studies.ts';
  import { mergeSuggestion, problemId, type JsonSchema, type Problem } from '#lib/importer-form.ts';
  import Button from './Button.svelte';
  import Card from './Card.svelte';
  import ImporterOptionsForm from './ImporterOptionsForm.svelte';
  import Notice from './Notice.svelte';

  let {
    importId,
    entry = $bindable(),
    file,
    importer,
    newConcepts,
    index,
    problems = [],
    disabled = false,
    onremove,
  }: {
    importId: number;
    entry: FileEntry;
    file: UploadedFile | undefined;
    importer: ImporterInfo | undefined;
    newConcepts: NewConcept[];
    /** Position in the manifest; dry-run errors refer to it. */
    index: number;
    problems?: Problem[];
    disabled?: boolean;
    onremove: () => void;
  } = $props();

  let preview = $state<FilePreview | null>(null);
  let error = $state('');
  let notes = $state<Record<string, MappingNote>>({});
  let suggesting = $state(false);
  let suggested = $state('');

  async function suggest() {
    if (!importer) return;
    suggesting = true;
    error = suggested = '';
    try {
      const result = await studies.suggest(importId, entry.file_id, entry.importer, entry.options);
      entry.options = mergeSuggestion(
        importer.options_schema as JsonSchema,
        entry.options,
        result.options,
      );
      notes = result.notes;
      const unsure = Object.values(result.notes).filter((note) => note.confidence < 0.6).length;
      suggested = `Suggested a mapping for ${Object.keys(result.notes).length} items${
        unsure ? `; ${unsure} marked “Check” need a closer look` : ''
      }. Nothing is saved until you click Save mapping.`;
    } catch (failure) {
      error = messageOf(failure);
    } finally {
      suggesting = false;
    }
  }

  $effect(() => {
    const [fileId, key] = [entry.file_id, entry.importer];
    preview = null;
    error = '';
    studies.preview(importId, fileId, key).then(
      (found) => (preview = found),
      (failure) => (error = messageOf(failure)),
    );
  });
</script>

<Card
  as="article"
  id={problemId(index)}
  tabindex={-1}
  class={[
    'grid gap-5 rounded-xl p-6 focus:outline-3 focus:outline-danger',
    problems.length && 'border-2 border-danger',
  ]}
>
  <header class="flex flex-wrap items-center gap-3">
    <h3 class="flex-1 text-[18px] font-bold">
      {file?.file_name ?? 'Missing file'}
      <small class="block text-[13px] font-normal text-[#637d85]">
        {importer?.label ?? entry.importer}
      </small>
    </h3>
    {#if importer?.suggests}
      <Button disabled={disabled || suggesting || !preview} onclick={suggest}>
        {suggesting ? 'Suggesting…' : 'Suggest mapping'}
      </Button>
    {/if}
    <Button variant="danger-link" {disabled} onclick={onremove}>Remove mapping</Button>
  </header>
  {#if suggesting}
    <p role="status" class="flex items-center gap-2 text-[14px] font-semibold">
      <LoaderCircle class="size-4 shrink-0 animate-spin text-action" aria-hidden="true" />
      Matching columns to standard concepts and letting the model review them… this can take a minute.
    </p>
  {/if}
  {#if suggested}<Notice role="status" tone="success">{suggested}</Notice>{/if}
  {#if error}<Notice role="alert">{error}</Notice>{/if}
  {#each problems.filter((problem) => !problem.option) as problem (problem.message)}
    <p class="rounded-lg bg-[#fbecec] px-4 py-2.5 font-semibold text-danger">{problem.message}</p>
  {/each}
  {#if !importer}
    <Notice role="alert">This importer is no longer installed.</Notice>
  {:else}
    {#if !preview && !error}<p role="status" class="text-[14px]">Reading the file…</p>{/if}
    <ImporterOptionsForm
      schema={importer.options_schema as JsonSchema}
      bind:value={entry.options}
      {preview}
      {notes}
      entry={index}
      {problems}
      {newConcepts}
      {disabled}
    />
  {/if}
</Card>
