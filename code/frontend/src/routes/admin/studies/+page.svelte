<script lang="ts">
  import LoaderCircle from '@lucide/svelte/icons/loader-circle';
  import { goto, invalidateAll } from '$app/navigation';
  import { messageOf } from '#lib/api/http.ts';
  import { studies, type AdminStudy } from '#lib/api/studies.ts';
  import Badge from '#lib/components/Badge.svelte';
  import Button from '#lib/components/Button.svelte';
  import DataTable from '#lib/components/DataTable.svelte';
  import Dialog from '#lib/components/Dialog.svelte';
  import Field from '#lib/components/Field.svelte';
  import FilterBar from '#lib/components/FilterBar.svelte';
  import Notice from '#lib/components/Notice.svelte';
  import PageHead from '#lib/components/PageHead.svelte';
  import type { PageProps } from './$types';

  let { data }: PageProps = $props();
  // Mirrors StudyMetadata.study_id, so the browser can say what is wrong before the request.
  const studyIdPattern = '[A-Za-z0-9][A-Za-z0-9_\\-]{1,39}';
  let search = $state('');
  let createOpen = $state(false);
  let saving = $state(false);
  let error = $state('');
  let draft = $state({ study_id: '', study_name: '', target_condition: '', protocol_type: '' });
  let description = $state('');
  let modalities = $state('');
  let deleting = $state<AdminStudy | null>(null);
  let deleteOpen = $state(false);
  let deleteError = $state('');
  let inProgress = $state(''); // study ID being deleted
  let deleted = $state('');

  const visible = $derived(
    data.studies.filter((study) =>
      `${study.study_id} ${study.study_name}`.toLowerCase().includes(search.toLowerCase()),
    ),
  );
  const label = (status: string) => status[0].toUpperCase() + status.slice(1);
  const linkLabel = (status: AdminStudy['status']) =>
    status === 'imported' ? 'View import' : status === 'missing' ? 'Restore' : 'Continue';

  function confirmDelete(study: AdminStudy) {
    deleting = study;
    deleteError = '';
    deleteOpen = true;
  }

  async function remove() {
    if (!deleting) return;
    const studyId = deleting.study_id;
    inProgress = studyId;
    deleted = deleteError = '';
    try {
      await studies.deleteStudy(studyId);
      await invalidateAll();
      deleteOpen = false;
      deleted = studyId;
    } catch (failure) {
      deleteError = messageOf(failure);
    } finally {
      inProgress = '';
    }
  }

  async function create(event: SubmitEvent) {
    event.preventDefault();
    saving = true;
    error = '';
    try {
      const created = await studies.create({
        ...draft,
        description: description || null,
        modalities: modalities
          .split(',')
          .map((item) => item.trim())
          .filter(Boolean),
      });
      await goto(`/admin/studies/${created.id}`);
    } catch (failure) {
      error = messageOf(failure);
    } finally {
      saving = false;
    }
  }
</script>

<PageHead title="Studies">
  <Button variant="primary" onclick={() => (createOpen = true)}>Import study</Button>
</PageHead>
{#if data.error}<Notice role="alert">{data.error}</Notice>{/if}
{#if deleted}
  <Notice role="status" tone="success">Study {deleted} was deleted.</Notice>
{/if}
<FilterBar>
  <input
    type="search"
    aria-label="Search studies"
    placeholder="Search by study ID or name"
    bind:value={search}
  />
</FilterBar>
<DataTable
  selectable={false}
  columns={['Study', 'Participants', 'Modalities', 'Status', 'Actions']}
  summary={`Showing ${visible.length} of ${data.studies.length} studies`}
>
  {#each visible as study (study.study_id)}
    <tr>
      <td>{study.study_name}<small>{study.study_id}</small></td>
      <td>{study.n_participants ?? '—'}</td>
      <td>{study.modalities || '—'}</td>
      <td>
        <Badge status={inProgress === study.study_id ? 'Deleting' : label(study.status)} />
      </td>
      <td>
        {#if study.import_id}
          <a class="px-1.5 font-semibold text-brand" href={`/admin/studies/${study.import_id}`}>
            {linkLabel(study.status)}
          </a>
        {/if}
        <Button
          variant="danger-link"
          aria-label={`Delete ${study.study_id}`}
          disabled={inProgress !== '' || study.status === 'queued' || study.status === 'running'}
          onclick={() => confirmDelete(study)}
        >
          Delete
        </Button>
      </td>
    </tr>
  {/each}
</DataTable>

<Dialog title="Import study" bind:open={createOpen}>
  <form id="create-study" class="grid gap-5" onsubmit={create}>
    <p class="text-[14px]">
      These details describe the study in the catalog that researchers and the question planner
      read. You upload and map the data files on the next page.
    </p>
    <Field
      label="Study ID"
      hint="Unique and permanent: it cannot be changed later. Letters, digits, - and _, for example IMO-011."
    >
      <input required pattern={studyIdPattern} bind:value={draft.study_id} />
    </Field>
    <Field label="Study name" hint="The title researchers see in the study list and in answers.">
      <input required bind:value={draft.study_name} />
    </Field>
    <Field
      label="Target condition"
      hint="The disease or population studied, for example Ovarian cancer. Free text only: to record a diagnosis for every patient, set the cohort condition when you map a file."
    >
      <input bind:value={draft.target_condition} />
    </Field>
    <Field
      label="Protocol type"
      hint="The study design, for example Case-control or Longitudinal cohort."
    >
      <input bind:value={draft.protocol_type} />
    </Field>
    <Field
      label="Modalities"
      hint="The kinds of data in the study, comma separated. Reuse existing terms such as clinical, lab, luminex, mass_spec, ngs, microscopy or imaging, so questions can filter studies by them."
    >
      <input bind:value={modalities} />
    </Field>
    <Field
      label="Description"
      hint="Aims, inclusion criteria and anything researchers should know; for public data, its licence and citation."
    >
      <input bind:value={description} />
    </Field>
    {#if error}<Notice role="alert">{error}</Notice>{/if}
  </form>
  {#snippet actions()}
    <Button variant="primary" type="submit" form="create-study" disabled={saving}>
      {saving ? 'Creating…' : 'Create import'}
    </Button>
  {/snippet}
</Dialog>
<Dialog title={`Delete ${deleting?.study_id ?? 'study'}?`} bind:open={deleteOpen}>
  <p>
    This permanently removes <strong>{deleting?.study_name}</strong> from the warehouse: its participants,
    measurements, observations, specimens and catalog entries, together with its uploaded files. Questions
    will no longer find it. This cannot be undone.
  </p>
  <p class="text-[14px]">The study ID can be imported again afterwards.</p>
  {#if inProgress}
    <p role="status" class="flex items-center gap-3 text-[14px] font-semibold">
      <LoaderCircle class="size-4 shrink-0 animate-spin text-danger" aria-hidden="true" />
      Deleting {inProgress}… The warehouse is rewritten without it, which can take a moment.
    </p>
  {/if}
  {#if deleteError}<Notice role="alert">{deleteError}</Notice>{/if}
  {#snippet actions()}
    <Button variant="danger" disabled={inProgress !== ''} onclick={remove}>
      {inProgress ? 'Deleting…' : 'Delete study'}
    </Button>
  {/snippet}
</Dialog>
