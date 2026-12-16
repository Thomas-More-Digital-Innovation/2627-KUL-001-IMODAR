<script lang="ts">
  import type { Snippet } from 'svelte';
  import Sidebar from './Sidebar.svelte';
  import WorkspaceNav from './WorkspaceNav.svelte';
  let { title, children }: { title: string; children: Snippet } = $props();
</script>

<div class="flex h-screen">
  <Sidebar><WorkspaceNav /></Sidebar>
  <main class="flex min-w-0 flex-1 flex-col">
    <header class="min-h-[72px] border border-[#adadad] bg-white px-[22px] py-5">
      <h1 class="truncate text-[26.5px]">{title}</h1>
    </header>
    {@render children()}
  </main>
</div>
