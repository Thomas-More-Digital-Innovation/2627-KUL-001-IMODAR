<script lang="ts">
  import type { MappingNote, NewConcept } from '#lib/api/studies.ts';
  import { problemId, problemsByItem, type Problem } from '#lib/importer-form.ts';
  import ConceptPicker from './ConceptPicker.svelte';
  import SuggestionNote from './SuggestionNote.svelte';

  type Map = Record<string, number | null>;
  let {
    label,
    items,
    value = $bindable(),
    newConcepts,
    notes = {},
    domain,
    allowDrop = false,
    entry,
    option,
    problems = [],
    disabled = false,
  }: {
    label: string;
    items: string[];
    value: Map | null | undefined;
    newConcepts: NewConcept[];
    notes?: Record<string, MappingNote>;
    domain?: string;
    /** Offer "Drop" so a value can mean "nothing", such as a diagnosis of no malignancy. */
    allowDrop?: boolean;
    /** File mapping index and setting name, when dry-run errors can point at these items. */
    entry?: number;
    option?: string;
    problems?: Problem[];
    disabled?: boolean;
  } = $props();

  const names = $derived([...new Set([...items, ...Object.keys(value ?? {})])]);
  const byItem = $derived(option ? problemsByItem(problems, option) : {});

  function set(item: string, concept: number | null | undefined, drop = false) {
    const next = { ...(value ?? {}) };
    if (drop) next[item] = null;
    else if (concept == null) delete next[item];
    else next[item] = concept;
    value = next;
  }
</script>

<fieldset class="grid gap-3 text-[14px]" {disabled}>
  <legend class="mb-1 font-semibold">{label}</legend>
  {#if names.length === 0}
    <p class="text-[#637d85]">Nothing was detected in the file.</p>
  {/if}
  {#each names as item (item)}
    {@const errors = byItem[item] ?? []}
    <div
      id={entry != null && option ? problemId(entry, option, item) : undefined}
      tabindex="-1"
      class={[
        'grid grid-cols-[minmax(120px,1fr)_2fr_auto] items-start gap-3 rounded-lg focus:outline-3 focus:outline-danger',
        errors.length && 'border-2 border-danger bg-[#fbecec] p-2',
      ]}
    >
      <span class="grid gap-1 pt-2.5">
        {item}
        {#each errors as message (message)}<small class="font-semibold text-danger">
            {message}
          </small>{/each}
        {#if notes[item]}<SuggestionNote note={notes[item]} />{/if}
      </span>
      <ConceptPicker
        label={`${label}: ${item}`}
        bind:value={() => value?.[item], (concept) => set(item, concept)}
        suggestions={notes[item]?.alternatives ?? []}
        {newConcepts}
        {domain}
        disabled={disabled || value?.[item] === null}
      />
      {#if allowDrop}
        <label class="flex items-center gap-1.5 pt-2.5 text-[13px]">
          <input
            type="checkbox"
            checked={value?.[item] === null}
            onchange={(event) => set(item, undefined, event.currentTarget.checked)}
          />
          Drop
        </label>
      {/if}
    </div>
  {/each}
</fieldset>
