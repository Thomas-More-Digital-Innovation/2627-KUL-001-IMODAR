<script lang="ts">
  import type { Snippet } from 'svelte';
  import ChevronDown from '@lucide/svelte/icons/chevron-down';
  import ChevronUp from '@lucide/svelte/icons/chevron-up';
  import { page } from '$app/state';
  import { auth } from '#lib/api/auth.ts';
  import { messageOf } from '#lib/api/http.ts';
  import Avatar from './Avatar.svelte';
  import Logo from './Logo.svelte';

  /** The workspace uses the dark sidebar; settings and the dashboard the light one, to show you left it. */
  let { tone = 'dark', children }: { tone?: 'dark' | 'light'; children: Snippet } = $props();
  const dark = $derived(tone === 'dark');
  const hover = $derived(dark ? 'hover:bg-white/12' : 'hover:bg-tint');
  const menuItem = $derived(['rounded-[17px] px-[13px] py-[5px] text-left', hover]);
  const panel = $derived([
    'rounded-[17px] border border-dashed text-[18px]',
    dark ? 'border-[#4ba1b1] bg-white/12' : 'border-field bg-surface',
  ]);
  let menuOpen = $state(false);
  let error = $state('');
  const user = $derived(page.data.user);

  async function logout() {
    try {
      await auth.logout();
      window.location.assign('/login');
    } catch (cause) {
      error = messageOf(cause);
    }
  }
</script>

<aside
  class={[
    'flex h-screen w-[clamp(230px,27vw,388px)] shrink-0 flex-col px-4 pt-[18px] pb-[13px]',
    dark ? 'bg-navy text-white' : 'border-r border-line bg-white text-navy',
  ]}
>
  <a class="pl-2" href="/"><Logo /></a>
  <div class="mt-[58px] flex min-h-0 flex-1 flex-col">{@render children()}</div>
  {#if menuOpen}
    <div class={[panel, 'mb-[5px] grid p-[5px]']} id="user-menu">
      <a class={menuItem} href="/settings/profile">Settings</a>
      {#if user?.role === 'admin'}<a class={menuItem} href="/admin/users">Dashboard</a>{/if}
      <button class={menuItem} onclick={logout}>Log out</button>
      {#if error}<p role="alert">{error}</p>{/if}
    </div>
  {/if}
  <button
    class={[panel, 'flex min-h-[63px] items-center gap-3.5 px-2.5 py-[5px] text-left']}
    aria-expanded={menuOpen}
    aria-controls="user-menu"
    onclick={() => (menuOpen = !menuOpen)}
  >
    <Avatar url={user?.avatar_url} />
    <span class="min-w-0 flex-1 overflow-hidden text-ellipsis">
      {user?.full_name}<br />{user?.email}
    </span>
    {#if menuOpen}
      <ChevronDown class="size-5 shrink-0" aria-hidden="true" />
    {:else}
      <ChevronUp class="size-5 shrink-0" aria-hidden="true" />
    {/if}
  </button>
</aside>
