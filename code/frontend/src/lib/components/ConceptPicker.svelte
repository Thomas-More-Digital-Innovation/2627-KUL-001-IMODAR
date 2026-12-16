<script lang="ts" module>
  import { SvelteMap } from 'svelte/reactivity';
  import type { Concept, NewConcept } from '#lib/api/studies.ts';
  // Names of concepts already looked up, shared by every picker on the page; null once a lookup
  // found that the concept is no longer in the warehouse.
  const known = new SvelteMap<number, string | null>();
  export function rememberConcepts(concepts: Concept[]): void {
    for (const concept of concepts) known.set(concept.concept_id, concept.concept_name);
  }
</script>

<script lang="ts">
  import X from '@lucide/svelte/icons/x';
  import { studies } from '#lib/api/studies.ts';
  import { messageOf } from '#lib/api/http.ts';

  let {
    label,
    value = $bindable(),
    domain,
    newConcepts = [],
    suggestions = [],
    disabled = false,
  }: {
    label: string;
    value: number | null | undefined;
    domain?: string;
    newConcepts?: NewConcept[];
    /** Offered before the admin types, best first, such as the alternatives of a suggested mapping. */
    suggestions?: Concept[];
    disabled?: boolean;
  } = $props();

  const id = $props.id();
  let query = $state('');
  let open = $state(false);
  let active = $state(0);
  let results = $state<Concept[]>([]);
  let error = $state('');

  const matchingNew = $derived(
    newConcepts
      .filter((concept) => concept.name.toLowerCase().includes(query.toLowerCase()))
      .map((concept) => ({
        concept_id: concept.placeholder_id,
        concept_name: `${concept.name} (new)`,
        domain_id: concept.domain,
        vocabulary_id: 'new',
        concept_code: null,
      })),
  );
  const options = $derived(
    query.trim().length < 2 ? [...suggestions, ...matchingNew] : [...results, ...matchingNew],
  );
  const display = $derived.by(() => {
    if (value == null) return '';
    const fresh = newConcepts.find((concept) => concept.placeholder_id === value);
    return fresh ? `${fresh.name} (new)` : (known.get(value) ?? `Concept ${value}`);
  });
  const missing = $derived(value != null && known.get(value) === null);

  $effect(() => rememberConcepts(suggestions));

  $effect(() => {
    if (value == null || value < 0 || known.has(value)) return;
    const wanted = value;
    studies.conceptsById([wanted]).then(
      (found) => {
        rememberConcepts(found);
        if (!found.some((concept) => concept.concept_id === wanted)) known.set(wanted, null);
      },
      () => {},
    );
  });

  let timer: ReturnType<typeof setTimeout> | undefined;
  function search(text: string) {
    query = text;
    open = true;
    active = 0;
    clearTimeout(timer);
    if (text.trim().length < 2) {
      results = [];
      return;
    }
    timer = setTimeout(async () => {
      try {
        results = await studies.searchConcepts(text, domain);
        rememberConcepts(results);
        error = '';
      } catch (failure) {
        error = messageOf(failure);
      }
    }, 250);
  }

  function choose(concept: Concept) {
    value = concept.concept_id;
    open = false;
    query = '';
  }

  function onkeydown(event: KeyboardEvent) {
    if (event.key === 'ArrowDown') active = Math.min(active + 1, options.length - 1);
    else if (event.key === 'ArrowUp') active = Math.max(active - 1, 0);
    else if (event.key === 'Enter' && open && options[active]) choose(options[active]);
    else if (event.key === 'Escape') open = false;
    else return;
    event.preventDefault();
  }
</script>

<div class="relative grid gap-1 text-[14px]">
  <label for={`${id}-input`} class="sr-only">{label}</label>
  <div class="flex items-center gap-2">
    <input
      id={`${id}-input`}
      class="h-10 w-full min-w-[220px] rounded-lg border border-field bg-white px-3"
      role="combobox"
      aria-expanded={open && options.length > 0}
      aria-controls={`${id}-list`}
      aria-autocomplete="list"
      aria-activedescendant={open && options[active] ? `${id}-${active}` : undefined}
      placeholder={display || 'Search concepts'}
      value={query}
      {disabled}
      oninput={(event) => search(event.currentTarget.value)}
      onfocus={() => (open = options.length > 0)}
      onblur={() => setTimeout(() => (open = false), 150)}
      {onkeydown}
    />
    {#if value != null && !disabled}
      <button
        type="button"
        class="px-1.5 font-semibold text-brand"
        aria-label={`Clear ${label}`}
        onclick={() => (value = null)}
      >
        <X class="size-4" aria-hidden="true" />
      </button>
    {/if}
  </div>
  {#if display}
    <small class={missing ? 'text-[12px] text-danger' : 'text-[12px] text-[#637d85]'}>
      Selected: {display}{missing ? ' — no longer in the warehouse; choose another concept.' : ''}
    </small>
  {/if}
  {#if error}<small role="alert" class="text-[12px] text-danger">{error}</small>{/if}
  {#if open && options.length}
    <ul
      id={`${id}-list`}
      role="listbox"
      aria-label={label}
      class="absolute top-11 z-10 max-h-72 w-full min-w-[320px] overflow-y-auto rounded-lg border border-field bg-white shadow-lg"
    >
      {#each options as option, index (option.concept_id)}
        <li
          id={`${id}-${index}`}
          role="option"
          aria-selected={index === active}
          class="cursor-pointer px-3 py-2 aria-selected:bg-tint"
          onmousedown={(event) => {
            event.preventDefault();
            choose(option);
          }}
        >
          <span>{option.concept_name}</span>
          <small class="block text-[12px] text-[#637d85]">
            {option.domain_id} · {option.vocabulary_id}{option.concept_code
              ? ` · ${option.concept_code}`
              : ''}
          </small>
        </li>
      {/each}
    </ul>
  {/if}
</div>
