<script lang="ts">
  import Plus from '@lucide/svelte/icons/plus';
  import Button from './Button.svelte';
  import { toValueMap } from '#lib/importer-form.ts';

  type Map = Record<string, string | null>;
  let {
    label,
    keys,
    value = $bindable(),
    disabled = false,
  }: {
    label: string;
    /** Values found in the file; without them the admin types the keys too. */
    keys?: string[];
    value: Map | null | undefined;
    disabled?: boolean;
  } = $props();

  let rows = $state<[string, string | null][]>(Object.entries(value ?? {}));
  const fixed = $derived(keys ? [...new Set([...keys, ...Object.keys(value ?? {})])] : null);
  const input = 'h-9 w-full rounded-lg border border-field bg-white px-2.5';

  function set(key: string, mapped: string | null | undefined) {
    const next = { ...(value ?? {}) };
    if (mapped === undefined || mapped === '') delete next[key];
    else next[key] = mapped;
    value = next;
  }

  function commitRows() {
    value = toValueMap(rows.filter(([key]) => key.trim() !== ''));
  }
</script>

<fieldset class="grid gap-2 text-[14px]" {disabled}>
  <legend class="mb-1 font-semibold">{label}</legend>
  {#if fixed}
    {#if fixed.length === 0}
      <p class="text-[#637d85]">The file has too many distinct values to map them one by one.</p>
    {/if}
    {#each fixed as key (key)}
      <div class="grid grid-cols-[minmax(120px,1fr)_minmax(140px,1.4fr)_auto] items-center gap-3">
        <span class="truncate" title={key}>{key}</span>
        <input
          class={input}
          aria-label={`${label}: ${key}`}
          placeholder="Keep as is"
          value={value?.[key] ?? ''}
          disabled={value?.[key] === null}
          oninput={(event) => set(key, event.currentTarget.value)}
        />
        <label class="flex items-center gap-1.5 text-[13px]">
          <input
            type="checkbox"
            checked={value?.[key] === null}
            onchange={(event) => set(key, event.currentTarget.checked ? null : undefined)}
          />
          Drop
        </label>
      </div>
    {/each}
  {:else}
    {#each rows as row, index (index)}
      <div class="grid grid-cols-[1fr_1fr_auto] items-center gap-3">
        <input
          class={input}
          aria-label={`${label}: key ${index + 1}`}
          bind:value={row[0]}
          oninput={commitRows}
        />
        <input
          class={input}
          aria-label={`${label}: value ${index + 1}`}
          value={row[1] ?? ''}
          oninput={(event) => {
            row[1] = event.currentTarget.value;
            commitRows();
          }}
        />
        <Button
          type="button"
          variant="danger-link"
          onclick={() => {
            rows.splice(index, 1);
            commitRows();
          }}
        >
          Remove
        </Button>
      </div>
    {/each}
    <Button
      type="button"
      variant="link"
      class="justify-self-start"
      onclick={() => rows.push(['', ''])}
    >
      <Plus class="size-4" aria-hidden="true" />Add row
    </Button>
  {/if}
</fieldset>
