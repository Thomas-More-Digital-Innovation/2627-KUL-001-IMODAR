<script lang="ts" generics="T extends number | null">
  import type { HTMLSelectAttributes } from 'svelte/elements';
  import { accessLevels } from '#lib/access.ts';
  let {
    value = $bindable(),
    unset,
    ...rest
  }: Omit<HTMLSelectAttributes, 'value'> & {
    value: T;
    /** Label of the option that clears the level, such as "Follow role"; omitted when required. */
    unset?: string;
  } = $props();
</script>

<select bind:value {...rest}>
  {#if unset}<option value={null}>{unset}</option>{/if}
  {#each accessLevels as level (level)}<option value={level}>Level {level}</option>{/each}
</select>
