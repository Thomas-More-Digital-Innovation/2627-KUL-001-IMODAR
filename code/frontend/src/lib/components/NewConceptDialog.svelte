<script lang="ts">
  import type { NewConcept } from '#lib/api/studies.ts';
  import Button from './Button.svelte';
  import ConceptPicker from './ConceptPicker.svelte';
  import Dialog from './Dialog.svelte';
  import Field from './Field.svelte';

  let {
    open = $bindable(false),
    existing,
    onadd,
  }: { open: boolean; existing: NewConcept[]; onadd: (concept: NewConcept) => void } = $props();

  const domains: NewConcept['domain'][] = ['Measurement', 'Observation', 'Condition', 'Specimen'];
  let name = $state('');
  let domain = $state<NewConcept['domain']>('Measurement');
  let synonyms = $state('');
  let parent = $state<number | null>(null);
  const valid = $derived(name.trim().length > 0);

  function add() {
    const lowest = Math.min(0, ...existing.map((concept) => concept.placeholder_id));
    onadd({
      placeholder_id: lowest - 1,
      name: name.trim(),
      domain,
      concept_class: 'Clinical Observation',
      synonyms: synonyms
        .split(',')
        .map((synonym) => synonym.trim())
        .filter(Boolean),
      parent_id: parent,
    });
    name = synonyms = '';
    parent = null;
    open = false;
  }
</script>

<Dialog title="New local concept (last resort)" bind:open>
  <p class="rounded-lg bg-warning-tint px-3 py-2 text-[13px] text-warning">
    <strong>Avoid creating local concepts.</strong> Local (<code>IMO_LOCAL</code>) concepts are
    non-standard and fragment cross-study queries. Only use this if no standard SNOMED, LOINC,
    Cancer Modifier, or OncoTree concept exists in OHDSI Athena.
  </p>
  <Field label="Name"><input bind:value={name} /></Field>
  <Field label="Domain">
    <select bind:value={domain}>
      {#each domains as option (option)}<option>{option}</option>{/each}
    </select>
  </Field>
  <Field label="Synonyms" hint="Comma separated, for example Dutch names or abbreviations">
    <input bind:value={synonyms} />
  </Field>
  <div class="grid gap-2 text-[14px]">
    <span>Broader concept (optional)</span>
    <ConceptPicker label="Broader concept" bind:value={parent} newConcepts={existing} />
  </div>
  {#snippet actions()}
    <Button variant="primary" disabled={!valid} onclick={add}>Add concept</Button>
  {/snippet}
</Dialog>
