<script lang="ts">
  import { changedSettings, groupFields, toSetting } from '#lib/access.ts';
  import { access, type FieldSetting, type RoleLevel, type StudyField } from '#lib/api/access.ts';
  import { messageOf } from '#lib/api/http.ts';
  import type { AdminStudy } from '#lib/api/studies.ts';
  import Button from './Button.svelte';
  import DataTable from './DataTable.svelte';
  import FieldRow from './FieldRow.svelte';
  import FilterBar from './FilterBar.svelte';
  import Notice from './Notice.svelte';

  let { studies, levels }: { studies: AdminStudy[]; levels: RoleLevel[] } = $props();
  let studyId = $state('');
  let search = $state('');
  let fields = $state<StudyField[]>([]);
  let drafts = $state<Record<string, FieldSetting>>({});
  let loading = $state(false);
  let saving = $state(false);
  let error = $state('');
  let message = $state('');
  const groups = $derived(groupFields(fields, search));
  const changed = $derived(changedSettings(fields, drafts));

  function show(loaded: StudyField[]) {
    fields = loaded;
    drafts = Object.fromEntries(loaded.map((field) => [field.key, toSetting(field)]));
  }

  async function pick(id: string) {
    studyId = id;
    show([]);
    error = '';
    message = '';
    if (!id) return;
    loading = true;
    try {
      const loaded = await access.fields(id);
      if (studyId === id) show(loaded.fields);
    } catch (failure) {
      if (studyId === id) error = messageOf(failure);
    } finally {
      if (studyId === id) loading = false;
    }
  }

  async function save() {
    saving = true;
    error = '';
    message = '';
    try {
      const count = changed.length;
      show((await access.setFields(studyId, changed)).fields);
      message = `Saved ${count} ${count === 1 ? 'field' : 'fields'}.`;
    } catch (failure) {
      error = messageOf(failure);
    } finally {
      saving = false;
    }
  }
</script>

<div class="grid gap-4 p-4">
  <p class="text-[13px] text-muted">
    Choose the access level someone needs to see each field in this study. Users see a field when
    their access level is at least the required level.
  </p>
  <FilterBar>
    <select
      aria-label="Study"
      value={studyId}
      onchange={(event) => pick(event.currentTarget.value)}
      disabled={saving}
    >
      <option value="">Choose a study</option>
      {#each studies as study (study.study_id)}
        <option value={study.study_id}>{study.study_name} ({study.study_id})</option>
      {/each}
    </select>
    <input
      type="search"
      aria-label="Search fields"
      placeholder="Search fields"
      bind:value={search}
    />
  </FilterBar>
  {#if error}<Notice role="alert">{error}</Notice>{/if}
  {#if message}<Notice role="status" tone="success">{message}</Notice>{/if}
  {#if loading}
    <p role="status" class="text-muted">Loading fields…</p>
  {:else if studyId}
    <DataTable
      selectable={false}
      scroll
      columns={['Field', 'Required level', 'Visible to']}
      summary={`${fields.length} fields · ${changed.length} unsaved ${changed.length === 1 ? 'change' : 'changes'}`}
    >
      {#each groups as group (group.kind)}
        <tr>
          <th colspan="3" scope="colgroup" class="bg-surface px-3 py-2 text-left">{group.label}</th>
        </tr>
        {#each group.fields as field (field.key)}
          <FieldRow {field} {levels} bind:setting={drafts[field.key]} disabled={saving} />
        {/each}
      {:else}
        <tr><td colspan="3" class="text-muted">No fields match.</td></tr>
      {/each}
    </DataTable>
    <div class="flex justify-end gap-2">
      <Button disabled={!changed.length || saving} onclick={() => show(fields)}>Cancel</Button>
      <Button variant="primary" disabled={!changed.length || saving} onclick={save}>
        {saving ? 'Saving…' : 'Save fields'}
      </Button>
    </div>
  {:else if studies.length}
    <p class="text-muted">Choose a study to see its fields.</p>
  {:else}
    <p class="text-muted">No imported studies yet.</p>
  {/if}
</div>
