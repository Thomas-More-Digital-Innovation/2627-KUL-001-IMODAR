<script lang="ts">
  import type { Snippet } from 'svelte';
  let {
    role,
    tone = 'warning',
    children,
  }: {
    role: 'note' | 'status' | 'alert';
    tone?: 'warning' | 'success';
    children: Snippet;
  } = $props();
  const tones = {
    warning: 'bg-warning-tint text-warning',
    success: 'bg-[#e6f3ec] text-[#2e6d50]',
  };
</script>

<p {role} class={['rounded-lg px-4 py-2.5', tones[tone]]}>{@render children()}</p>
