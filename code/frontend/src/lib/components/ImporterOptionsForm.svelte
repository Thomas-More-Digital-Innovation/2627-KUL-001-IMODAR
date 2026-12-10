<script lang="ts">
  import type { FilePreview, MappingNote, NewConcept } from '#lib/api/studies.ts';
  import {
    formFields,
    problemId,
    targetChoices,
    type ColumnMapping,
    type FormField,
    type JsonSchema,
    type Problem,
  } from '#lib/importer-form.ts';
  import ColumnMappingTable from './ColumnMappingTable.svelte';
  import ConceptMapEditor from './ConceptMapEditor.svelte';
  import ConceptPicker from './ConceptPicker.svelte';
  import Field from './Field.svelte';
  import ValueMapEditor from './ValueMapEditor.svelte';

  let {
    schema,
    value = $bindable(),
    preview,
    newConcepts,
    notes = {},
    entry = 0,
    problems = [],
    disabled = false,
  }: {
    schema: JsonSchema;
    value: Record<string, unknown>;
    preview: FilePreview | null;
    newConcepts: NewConcept[];
    /** Why each column or item was suggested, keyed by its name. */
    notes?: Record<string, MappingNote>;
    /** Index of this file mapping and its dry-run errors, to mark where they are. */
    entry?: number;
    problems?: Problem[];
    disabled?: boolean;
  } = $props();

  const fields = $derived(formFields(schema));
  const sheets = $derived(preview?.sheets ?? []);

  function columnsOf(field: FormField) {
    const name = value[field.sheetField ?? 'sheet'];
    return (sheets.find((sheet) => sheet.name === name) ?? sheets[0])?.columns ?? [];
  }

  function set(name: string, next: unknown) {
    value = { ...value, [name]: next };
  }

  function fromInput(field: FormField, raw: string): unknown {
    if (raw === '') return field.nullable ? null : field.kind === 'text' ? '' : undefined;
    return field.kind === 'integer' || field.kind === 'number' ? Number(raw) : raw;
  }
</script>

<fieldset class="grid gap-5" {disabled}>
  {#each fields as field (field.name)}
    {@const current = value[field.name]}
    {@const settingErrors = problems.filter((p) => p.option === field.name && !p.item)}
    <div
      id={problemId(entry, field.name)}
      tabindex="-1"
      class={[
        'grid gap-2 rounded-lg focus:outline-3 focus:outline-danger',
        settingErrors.length && 'border-2 border-danger bg-[#fbecec] p-3',
      ]}
    >
      {#if field.kind === 'boolean'}
        <label class="flex items-center gap-2 text-[14px]">
          <input
            type="checkbox"
            checked={Boolean(current)}
            onchange={(event) => set(field.name, event.currentTarget.checked)}
          />
          {field.label}
          {#if field.description}<small class="text-[12px] text-[#637d85]">
              {field.description}
            </small>{/if}
        </label>
      {:else if field.kind === 'concept'}
        <div class="grid gap-2 text-[14px]">
          <span>{field.label}</span>
          {#if field.description}<small class="text-[12px]">{field.description}</small>{/if}
          <ConceptPicker
            label={field.label}
            bind:value={() => current as number | null, (concept) => set(field.name, concept)}
            {newConcepts}
            {disabled}
          />
        </div>
      {:else if field.kind === 'value-map'}
        <ValueMapEditor
          label={field.label}
          bind:value={() => current as Record<string, string | null>, (map) => set(field.name, map)}
          {disabled}
        />
      {:else if field.kind === 'analyte-map'}
        <ConceptMapEditor
          label={field.label}
          items={preview?.items ?? []}
          {entry}
          option={field.name}
          {problems}
          bind:value={() => current as Record<string, number | null>, (map) => set(field.name, map)}
          {notes}
          {newConcepts}
          {disabled}
        />
      {:else if field.kind === 'column-mapping'}
        <ColumnMappingTable
          columns={columnsOf(field)}
          targets={targetChoices(field.itemSchema, schema)}
          idColumn={typeof value.id_column === 'string' ? value.id_column : undefined}
          {entry}
          option={field.name}
          {problems}
          bind:value={() => current as Record<string, ColumnMapping>, (map) => set(field.name, map)}
          {notes}
          {newConcepts}
          {disabled}
        />
      {:else}
        <Field
          label={field.required ? `${field.label} (required)` : field.label}
          hint={field.description}
        >
          {#if field.kind === 'enum' || ((field.kind === 'sheet' || field.kind === 'column') && sheets.length)}
            {@const choices =
              field.kind === 'sheet'
                ? sheets.map((sheet) => sheet.name)
                : field.kind === 'column'
                  ? columnsOf(field).map((column) => column.name)
                  : field.choices}
            <select
              value={current ?? ''}
              onchange={(event) => set(field.name, fromInput(field, event.currentTarget.value))}
            >
              {#if !field.required}<option value="">
                  {field.kind === 'sheet' ? 'First sheet' : 'None'}
                </option>{/if}
              {#if field.required && current == null}<option value="" disabled>Choose…</option>{/if}
              {#each choices as choice (choice)}<option>{choice}</option>{/each}
            </select>
          {:else}
            <input
              type={field.kind === 'text' ? 'text' : 'number'}
              step={field.kind === 'integer' ? 1 : 'any'}
              value={current ?? ''}
              oninput={(event) => set(field.name, fromInput(field, event.currentTarget.value))}
            />
          {/if}
        </Field>
      {/if}
      {#each settingErrors as problem (problem.message)}
        <p class="text-[13px] font-semibold text-danger">{problem.message}</p>
      {/each}
    </div>
  {/each}
</fieldset>
