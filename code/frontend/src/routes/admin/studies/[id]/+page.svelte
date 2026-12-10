<script lang="ts">
  import { untrack } from 'svelte';
  import { goto } from '$app/navigation';
  import { messageOf } from '#lib/api/http.ts';
  import { isEditable, studies, type DryRun, type StudyManifest } from '#lib/api/studies.ts';
  import Badge from '#lib/components/Badge.svelte';
  import Button from '#lib/components/Button.svelte';
  import Card from '#lib/components/Card.svelte';
  import Dialog from '#lib/components/Dialog.svelte';
  import DryRunReport from '#lib/components/DryRunReport.svelte';
  import FileMapping from '#lib/components/FileMapping.svelte';
  import NewConceptDialog from '#lib/components/NewConceptDialog.svelte';
  import Notice from '#lib/components/Notice.svelte';
  import PageHead from '#lib/components/PageHead.svelte';
  import StudyFiles from '#lib/components/StudyFiles.svelte';
  import { defaults, problemId, type JsonSchema } from '#lib/importer-form.ts';
  import type { PageProps } from './$types';

  let { data }: PageProps = $props();
  // Deeply reactive working copies; the server copy only changes through this page.
  const initial = untrack(() => structuredClone(data.studyImport));
  let current = $state(initial);
  let manifest = $state<StudyManifest>(structuredClone(initial.manifest));
  let files = $state(initial.files);
  let report = $state<DryRun | null>(null);
  let busy = $state('');
  let error = $state('');
  let conceptOpen = $state(false);
  let discardOpen = $state(false);
  let newFile = $state<number | null>(null);
  let newImporter = $state('');

  const editable = $derived(isEditable(current.status));
  const unsaved = $derived(JSON.stringify(manifest) !== JSON.stringify(current.manifest));
  const importerByKey = $derived(new Map(data.importers.map((item) => [item.key, item])));
  const extensions = $derived([...new Set(data.importers.flatMap((item) => item.extensions))]);
  const mapped = $derived(new Set(manifest.files?.map((entry) => entry.file_id)));
  const fitting = $derived.by(() => {
    const name = files.find((file) => file.id === newFile)?.file_name.toLowerCase() ?? '';
    return data.importers.filter((item) => item.extensions.some((ext) => name.endsWith(ext)));
  });
  const ready = $derived(!unsaved && report !== null && report.errors === 0);
  const missing = $derived(current.status === 'succeeded' && !current.in_warehouse);
  const label = (status: string) => status[0].toUpperCase() + status.slice(1);

  async function act(name: string, work: () => Promise<void>) {
    busy = name;
    error = '';
    try {
      await work();
    } catch (failure) {
      error = messageOf(failure);
    } finally {
      busy = '';
    }
  }

  function addMapping() {
    const importer = importerByKey.get(newImporter);
    if (newFile === null || !importer) return;
    const options = defaults(importer.options_schema as JsonSchema);
    manifest.files = [
      ...(manifest.files ?? []),
      { file_id: newFile, importer: importer.key, options },
    ];
    newFile = null;
    newImporter = '';
    report = null;
  }

  const save = () =>
    act('save', async () => {
      const saved = await studies.saveManifest(current.id, manifest);
      // Cloned before it becomes $state: browsers cannot clone the proxy that $state wraps it in.
      manifest = structuredClone(saved.manifest);
      current = saved;
      report = null;
    });
  let checkError = $state('');
  async function check() {
    busy = 'check';
    checkError = '';
    try {
      report = await studies.dryRun(current.id);
    } catch (failure) {
      report = null;
      checkError = messageOf(failure);
    } finally {
      busy = '';
    }
  }

  type LogLine = DryRun['log'][number];
  const errorsFor = (index: number) =>
    report?.log.filter((line) => line.level === 'ERROR' && line.entry === index) ?? [];
  function describe(line: LogLine): string {
    const entry = line.entry != null ? manifest.files?.[line.entry] : undefined;
    const label = entry ? importerByKey.get(entry.importer)?.label : undefined;
    return [line.file_name || 'Mapping', label && `(${label})`].filter(Boolean).join(' ');
  }
  function locate(line: LogLine) {
    if (line.entry == null) return;
    const target =
      document.getElementById(problemId(line.entry, line.option, line.item)) ??
      document.getElementById(problemId(line.entry, line.option)) ??
      document.getElementById(problemId(line.entry));
    target?.scrollIntoView({ behavior: 'smooth', block: 'center' });
    target?.focus({ preventScroll: true });
  }
  const run = () => act('run', async () => void (current = await studies.run(current.id)));
  const restore = () =>
    act('restore', async () => {
      const reopened = await studies.reopen(current.id);
      manifest = structuredClone(reopened.manifest);
      current = reopened;
      report = null;
    });
  const discard = () =>
    act('discard', async () => {
      await studies.discard(current.id);
      await goto('/admin/studies');
    });

  $effect(() => {
    if (current.status !== 'queued' && current.status !== 'running') return;
    const timer = setInterval(async () => {
      try {
        current = await studies.get(current.id);
      } catch (failure) {
        error = messageOf(failure);
      }
    }, 2000);
    return () => clearInterval(timer);
  });
</script>

<PageHead title={`Import ${current.study_id}`}>
  <Badge status={missing ? 'Missing' : label(current.status)} />
  {#if editable}
    <Button variant="danger-outline" onclick={() => (discardOpen = true)}>Discard import</Button>
  {/if}
</PageHead>
<p class="text-[15px]">{manifest.study_name}</p>
{#if error}<Notice role="alert">{error}</Notice>{/if}

<Card class="grid gap-4 rounded-xl p-6">
  <h2 class="text-[20px] font-bold">1. Files</h2>
  <StudyFiles importId={current.id} bind:files {extensions} {mapped} disabled={!editable} />
</Card>

<Card class="grid gap-5 rounded-xl p-6">
  <div class="flex flex-wrap items-center gap-3">
    <h2 class="flex-1 text-[20px] font-bold">2. Mapping</h2>
    <Button disabled={!editable} onclick={() => (conceptOpen = true)}>New concept</Button>
  </div>
  {#if manifest.new_concepts?.length}
    <ul class="flex flex-wrap gap-2 text-[13px]" aria-label="New concepts">
      {#each manifest.new_concepts as concept (concept.placeholder_id)}
        <li class="rounded-[14px] bg-tint px-3 py-1">{concept.name} · {concept.domain}</li>
      {/each}
    </ul>
  {/if}
  {#each manifest.files ?? [] as entry, index (`${entry.file_id}-${entry.importer}-${index}`)}
    <FileMapping
      importId={current.id}
      bind:entry={manifest.files![index]}
      file={files.find((file) => file.id === entry.file_id)}
      importer={importerByKey.get(entry.importer)}
      newConcepts={manifest.new_concepts ?? []}
      disabled={!editable}
      {index}
      problems={errorsFor(index)}
      onremove={() => (manifest.files = manifest.files!.filter((_, i) => i !== index))}
    />
  {/each}
  {#if editable}
    <div class="flex flex-wrap items-end gap-3 text-[14px]">
      <label class="grid gap-1">
        File
        <select class="h-11 rounded-lg border border-field bg-white pl-3" bind:value={newFile}>
          <option value={null}>Choose a file…</option>
          {#each files as file (file.id)}<option value={file.id}>{file.file_name}</option>{/each}
        </select>
      </label>
      <label class="grid gap-1">
        Read as
        <select
          class="h-11 rounded-lg border border-field bg-white pl-3"
          bind:value={newImporter}
          disabled={newFile === null}
        >
          <option value="">Choose a format…</option>
          {#each fitting as item (item.key)}<option value={item.key}>{item.label}</option>{/each}
        </select>
      </label>
      <Button disabled={newFile === null || !newImporter} onclick={addMapping}>Add mapping</Button>
    </div>
    <div class="flex items-center gap-3">
      <Button variant="primary" disabled={!unsaved || busy !== ''} onclick={save}>
        {busy === 'save' ? 'Saving…' : 'Save mapping'}
      </Button>
      {#if unsaved}<span role="status" class="text-[14px] text-warning">Unsaved changes</span>{/if}
    </div>
  {/if}
</Card>

<Card class="grid gap-4 rounded-xl p-6">
  <h2 class="text-[20px] font-bold">3. Check</h2>
  <p class="text-[14px]">A dry run reads every file as mapped without changing the warehouse.</p>
  <Button
    class="justify-self-start"
    disabled={!editable || unsaved || !manifest.files?.length || busy !== ''}
    onclick={check}
  >
    {busy === 'check' ? 'Checking…' : 'Run dry run'}
  </Button>
  {#if checkError}
    <Notice role="alert">The dry run could not start: {checkError}</Notice>
  {/if}
  {#if report}<DryRunReport {report} {describe} onlocate={locate} />{/if}
</Card>

<Card class="grid gap-4 rounded-xl p-6">
  <h2 class="text-[20px] font-bold">4. Import</h2>
  {#if missing}
    <Notice role="alert">
      This import succeeded, but the study is no longer in the warehouse, for example because an
      older backup was restored. Questions will not find it.
    </Notice>
    <p class="text-[14px]">
      Restoring turns the import back into a draft with its uploaded files and mapping. Run a dry
      run, then import it again.
    </p>
    <Button variant="primary" class="justify-self-start" disabled={busy !== ''} onclick={restore}>
      {busy === 'restore' ? 'Restoring…' : 'Restore import'}
    </Button>
  {:else if current.status === 'succeeded'}
    <Notice role="status">The study was imported and can be queried now.</Notice>
    {#if current.summary}
      <DryRunReport report={current.summary} />
      {#if current.summary.terminology_indexed === false}
        <Notice role="alert">
          The terminology search index could not be rebuilt; new concepts may not resolve until it
          is.
        </Notice>
      {/if}
    {/if}
  {:else if current.status === 'queued' || current.status === 'running'}
    <p role="status" class="text-[14px]">Importing… this page updates by itself.</p>
  {:else}
    {#if current.error}<Notice role="alert">{current.error}</Notice>{/if}
    <p class="text-[14px]">
      Run a dry run without errors first. To change the study later, delete it and import it again.
    </p>
    <Button
      variant="primary"
      class="justify-self-start"
      disabled={!ready || busy !== ''}
      onclick={run}
    >
      {busy === 'run' ? 'Starting…' : 'Import study'}
    </Button>
  {/if}
</Card>

<NewConceptDialog
  bind:open={conceptOpen}
  existing={manifest.new_concepts ?? []}
  onadd={(concept) => (manifest.new_concepts = [...(manifest.new_concepts ?? []), concept])}
/>
<Dialog title="Discard import?" bind:open={discardOpen}>
  <p>This deletes the import and its uploaded files. Nothing was added to the warehouse.</p>
  {#snippet actions()}
    <Button variant="danger" disabled={busy !== ''} onclick={discard}>Discard import</Button>
  {/snippet}
</Dialog>
