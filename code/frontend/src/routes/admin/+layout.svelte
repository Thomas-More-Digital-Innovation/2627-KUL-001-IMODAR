<script lang="ts">
  import BookOpen from '@lucide/svelte/icons/book-open';
  import FlaskConical from '@lucide/svelte/icons/flask-conical';
  import User from '@lucide/svelte/icons/user';
  import Users from '@lucide/svelte/icons/users';
  import SettingsNav from '#lib/components/SettingsNav.svelte';
  import Sidebar from '#lib/components/Sidebar.svelte';
  import type { LayoutProps } from './$types';
  let { children }: LayoutProps = $props();
  const links = [
    { href: '/admin/users', label: 'Users', icon: User },
    { href: '/admin/studies', label: 'Studies', icon: FlaskConical },
    { href: '/admin/vocabularies', label: 'Vocabularies', icon: BookOpen },
    { href: '/admin/access', label: 'Resource access', icon: Users },
  ];
</script>

<div class="flex h-screen">
  <Sidebar tone="light"><SettingsNav label="Dashboard" {links} /></Sidebar>
  <!-- The admin designs use the brand colour for primary actions. -->
  <main
    class="grid min-w-0 flex-1 content-start gap-4 overflow-y-auto bg-admin-canvas px-12 py-10 font-admin [--color-action:var(--color-brand)]"
  >
    {@render children()}
  </main>
</div>
