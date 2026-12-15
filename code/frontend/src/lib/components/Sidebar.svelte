<script lang="ts">
  import { onMount } from 'svelte';
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import { auth } from '#lib/api/auth.ts';
  import { messageOf } from '#lib/api/http.ts';
  import { analyses } from '#lib/analyses.svelte.ts';
  import AnalysisList from './AnalysisList.svelte';
  import Logo from './Logo.svelte';
  const menuItem = 'rounded-[17px] px-[13px] py-[5px] text-left hover:bg-white/12';
  const panel = 'rounded-[17px] border border-dashed border-[#4ba1b1] bg-white/12 text-[18px]';
  let menuOpen = $state(false);
  let error = $state('');
  const user = $derived(page.data.user);
  const onStudies = $derived(page.url.pathname === '/studies');

  onMount(() => void analyses.load());

  // Analyses live on the workspace page, so opening one from elsewhere goes back there.
  async function open(id: number | null) {
    if (page.url.pathname !== '/') await goto('/');
    await analyses.select(id);
  }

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
  class="flex h-screen w-[clamp(230px,27vw,388px)] shrink-0 flex-col bg-navy px-4 pt-[18px] pb-[13px] text-white"
>
  <a class="pl-2" href="/"><Logo /></a>
  <button
    class="mt-[58px] min-h-[55px] rounded-lg bg-white px-[9px] text-left text-[23.7px] text-navy"
    disabled={analyses.busy}
    onclick={() => open(null)}
  >
    + New analysis
  </button>
  <a
    class={[
      'mt-3 mb-9 flex min-h-[55px] items-center rounded-lg border border-white/60 px-[9px] text-[23.7px] hover:bg-white/12',
      onStudies && 'bg-white/12',
    ]}
    href="/studies"
    aria-current={onStudies ? 'page' : undefined}
  >
    All studies
  </a>
  <AnalysisList {open} highlight={!onStudies} />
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
    <img
      class="size-[41px] rounded-full object-cover"
      src={user?.avatar_url ?? '/images/avatar.svg'}
      alt=""
    />
    <span class="min-w-0 flex-1 overflow-hidden text-ellipsis">
      {user?.full_name}<br />{user?.email}
    </span><b aria-hidden="true">
      {menuOpen ? '↓' : '↑'}
    </b>
  </button>
</aside>
