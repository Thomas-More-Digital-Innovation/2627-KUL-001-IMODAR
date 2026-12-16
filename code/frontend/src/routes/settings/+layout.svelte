<script lang="ts">
  import Shield from '@lucide/svelte/icons/shield';
  import User from '@lucide/svelte/icons/user';
  import SettingsNav from '#lib/components/SettingsNav.svelte';
  import Sidebar from '#lib/components/Sidebar.svelte';
  import type { LayoutProps } from './$types';
  let { children }: LayoutProps = $props();
  const links = [
    { href: '/settings/profile', label: 'Profile', icon: User },
    { href: '/settings/security', label: 'Security', icon: Shield },
  ];
</script>

<div class="flex h-screen">
  <Sidebar tone="light"><SettingsNav label="Settings" {links} /></Sidebar>
  <main class="min-w-0 flex-1 overflow-y-auto px-[54px] py-[68px]">
    <div class="max-w-[950px]">{@render children()}</div>
  </main>
</div>
