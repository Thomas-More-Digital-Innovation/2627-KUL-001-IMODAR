<script lang="ts">
  import type { Component } from 'svelte';
  import ArrowLeft from '@lucide/svelte/icons/arrow-left';
  import { page } from '$app/state';

  let {
    label,
    links,
  }: { label: string; links: { href: string; label: string; icon: Component }[] } = $props();
</script>

<a
  class="mb-9 flex min-h-[55px] items-center gap-2 rounded-lg bg-navy px-[9px] text-[23.7px] text-white"
  href="/"
>
  <ArrowLeft class="size-6 shrink-0" aria-hidden="true" />Back to workspace
</a>
<h2 class="mb-2.5 text-[26.5px]">{label}</h2>
<nav class="flex-1 overflow-y-auto" aria-label={label}>
  {#each links as link (link.href)}
    {@const Icon = link.icon}
    <a
      class="flex min-h-[63px] items-center gap-3 rounded-[17px] px-[17px] text-[20px] text-body hover:bg-tint aria-[current]:bg-tint aria-[current]:text-navy"
      href={link.href}
      aria-current={page.url.pathname.startsWith(link.href) ? 'page' : undefined}
    >
      <Icon class="size-6 shrink-0" aria-hidden="true" />{link.label}
    </a>
  {/each}
</nav>
