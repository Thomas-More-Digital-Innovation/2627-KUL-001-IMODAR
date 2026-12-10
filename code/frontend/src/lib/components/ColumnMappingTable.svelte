<script lang="ts">
  import type { ColumnPreview, MappingNote, NewConcept } from '#lib/api/studies.ts';
  import {
    CONCEPT_TARGETS,
    MAPPED_TARGETS,
    mappingsFor,
    problemId,
    problemsByItem,
    valueNotes,
    type ColumnMapping,
    type Problem,
  } from '#lib/importer-form.ts';
  import ConceptMapEditor from './ConceptMapEditor.svelte';
  import ConceptPicker from './ConceptPicker.svelte';
  import SuggestionNote from './SuggestionNote.svelte';
  import ValueMapEditor from './ValueMapEditor.svelte';

  let {
    columns,
    targets,
    idColumn,
    value = $bindable(),
    newConcepts,
    notes = {},
    entry = 0,
    option = 'columns',
    problems = [],
    disabled = false,
  }: {
    columns: ColumnPreview[];
    targets: string[];
    idColumn?: string;
    value: Record<string, ColumnMapping> | null | undefined;
    newConcepts: NewConcept[];
    /** Why each column or item was suggested, keyed by its name. */
    notes?: Record<string, MappingNote>;
    /** Index of the file mapping and name of this setting, to locate dry-run errors. */
    entry?: number;
    option?: string;
    problems?: Problem[];
    disabled?: boolean;
  } = $props();

  const mappings = $derived(
    mappingsFor(
      columns.map((column) => column.name),
      value ?? {},
      idColumn,
    ),
  );
  const shown = $derived(columns.filter((column) => column.name !== idColumn));
  const byItem = $derived(problemsByItem(problems, option));
  // Mapped earlier but absent from this sheet: shown so their errors have somewhere to point.
  const missing = $derived(
    columns.length
      ? Object.keys(value ?? {}).filter(
          (name) => name !== idColumn && !columns.some((column) => column.name === name),
        )
      : [],
  );
  const domains: Record<string, string> = {
    measurement: 'Measurement',
    observation: 'Observation',
  };
  const small = 'h-9 rounded-lg border border-field bg-white px-2.5';

  function update(name: string, change: Partial<ColumnMapping>) {
    value = { ...mappings, [name]: { ...mappings[name], ...change } };
  }

  function sample(column: ColumnPreview): string {
    if (!column.values.length) return `${column.distinct_count} distinct values`;
    const head = column.values.slice(0, 4).join(', ');
    return column.values.length > 4 ? `${head}, …` : head;
  }
</script>

<fieldset class="grid gap-3" {disabled}>
  <legend class="mb-1 text-[14px] font-semibold">Columns</legend>
  {#if !shown.length}
    <p class="text-[14px] text-[#637d85]">Choose the sheet to see its columns.</p>
  {/if}
  {#each missing as name (name)}
    <div
      id={problemId(entry, option, name)}
      tabindex="-1"
      class="flex flex-wrap items-center gap-3 rounded-xl border-2 border-danger bg-[#fbecec] p-4 focus:outline-3 focus:outline-danger"
    >
      <p class="flex-1">
        <strong>{name}</strong> is mapped but not in this sheet.
        {#each byItem[name] ?? [] as message (message)}<span class="block text-danger">
            {message}
          </span>{/each}
      </p>
      <button
        type="button"
        class="px-1.5 font-semibold text-danger"
        onclick={() => {
          const rest = { ...(value ?? {}) };
          delete rest[name];
          value = rest;
        }}
      >
        Remove mapping
      </button>
    </div>
  {/each}
  {#each shown as column (column.name)}
    {@const mapping = mappings[column.name]}
    {@const errors = byItem[column.name] ?? []}
    <div
      id={problemId(entry, option, column.name)}
      tabindex="-1"
      class={[
        'grid gap-3 rounded-xl bg-white p-4 focus:outline-3 focus:outline-danger',
        errors.length ? 'border-2 border-danger' : 'border border-line',
      ]}
    >
      {#if errors.length}
        <ul
          class="grid gap-1 text-[13px] font-semibold text-danger"
          aria-label={`Errors in ${column.name}`}
        >
          {#each errors as message (message)}<li>{message}</li>{/each}
        </ul>
      {/if}
      <div class="flex flex-wrap items-center gap-4">
        <div class="min-w-[200px] flex-1">
          <p class="font-semibold">{column.name}</p>
          <small class="text-[12px] text-[#637d85]">{sample(column)}</small>
          {#if notes[column.name]}<SuggestionNote note={notes[column.name]} />{/if}
        </div>
        <label class="flex items-center gap-2 text-[14px]">
          Maps to
          <select
            class="h-9 rounded-lg border border-field bg-white pl-2.5"
            value={mapping.target}
            onchange={(event) => {
              value = { ...mappings, [column.name]: { target: event.currentTarget.value } };
            }}
          >
            {#each targets as target (target)}<option value={target}>{target}</option>{/each}
          </select>
        </label>
      </div>

      {#if CONCEPT_TARGETS.includes(mapping.target)}
        <ConceptPicker
          label={`Concept for ${column.name}`}
          bind:value={
            () => mapping.concept_id, (concept) => update(column.name, { concept_id: concept })
          }
          domain={domains[mapping.target]}
          suggestions={notes[column.name]?.alternatives ?? []}
          {newConcepts}
          {disabled}
        />
      {/if}
      {#if mapping.target === 'measurement'}
        <div class="flex flex-wrap gap-4 text-[14px]">
          <label class="grid gap-1">
            Unit
            <input
              class={small}
              value={mapping.unit ?? ''}
              oninput={(event) => update(column.name, { unit: event.currentTarget.value || null })}
            />
          </label>
          <label class="grid gap-1">
            Value type
            <input
              class={small}
              value={mapping.value_type ?? 'value'}
              oninput={(event) => update(column.name, { value_type: event.currentTarget.value })}
            />
          </label>
          <label class="flex items-center gap-2 self-end pb-2">
            <input
              type="checkbox"
              checked={mapping.zero_is_null ?? false}
              onchange={(event) =>
                update(column.name, { zero_is_null: event.currentTarget.checked })}
            />
            Treat 0 as missing
          </label>
        </div>
      {:else if mapping.target === 'condition'}
        <ConceptMapEditor
          label={`Diagnoses in ${column.name}`}
          items={column.values}
          bind:value={() => mapping.concept_map, (map) => update(column.name, { concept_map: map })}
          domain="Condition"
          allowDrop
          notes={valueNotes(notes, column.name)}
          {newConcepts}
          {disabled}
        />
      {:else if MAPPED_TARGETS.includes(mapping.target)}
        <details>
          <summary class="cursor-pointer text-[14px] font-semibold text-brand">
            Normalise values ({Object.keys(mapping.value_map ?? {}).length} mapped)
          </summary>
          <div class="pt-3">
            <ValueMapEditor
              label={`Values of ${column.name}`}
              keys={column.values}
              bind:value={() => mapping.value_map, (map) => update(column.name, { value_map: map })}
              {disabled}
            />
          </div>
        </details>
      {/if}
    </div>
  {/each}
</fieldset>
