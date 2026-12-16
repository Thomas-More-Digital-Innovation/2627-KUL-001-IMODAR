<script lang="ts">
  import Avatar from './Avatar.svelte';
  import { invalidateAll } from '$app/navigation';
  import { sameIds, titleCase, userStudyGrants } from '#lib/access.ts';
  import { access, type ManagedUser } from '#lib/api/access.ts';
  import { messageOf } from '#lib/api/http.ts';
  import type { AdminStudy } from '#lib/api/studies.ts';
  import Button from './Button.svelte';
  import Notice from './Notice.svelte';
  import StudyChecklist from './StudyChecklist.svelte';

  let { users, studies }: { users: ManagedUser[]; studies: AdminStudy[] } = $props();
  let search = $state('');
  let selectedId = $state<number | null>(null);
  let busy = $state(false);
  let error = $state('');
  let message = $state('');
  const visible = $derived(
    users.filter((user) =>
      `${user.full_name} ${user.email}`.toLowerCase().includes(search.toLowerCase()),
    ),
  );
  const selected = $derived(users.find((user) => user.id === selectedId) ?? users[0]);
  const isAdmin = $derived(selected?.role === 'admin');
  const grants = $derived(
    selected ? userStudyGrants(selected) : { viaRole: new Set<string>(), personal: [] as string[] },
  );
  let granted = $derived([...grants.personal]);
  const changed = $derived(!!selected && !sameIds(granted, grants.personal));

  function select(user: ManagedUser) {
    selectedId = user.id;
    error = '';
    message = '';
  }

  async function save() {
    if (!selected) return;
    busy = true;
    error = '';
    message = '';
    try {
      await access.setStudies(selected.id, granted);
      await invalidateAll();
      message = `Study access saved for ${selected.full_name}.`;
    } catch (failure) {
      error = messageOf(failure);
    } finally {
      busy = false;
    }
  }
</script>

<div class="grid min-h-[620px] grid-cols-[327px_1fr]">
  <div class="flex flex-col border-r-3 border-[#ededed]">
    <input
      class="mx-[7px] mt-[9px] mb-1 h-[50px] rounded-lg border border-[#cacaca] bg-white px-3.5"
      type="search"
      aria-label="Search users"
      placeholder="Search users"
      bind:value={search}
    />
    {#each visible as user (user.id)}
      <button
        class="flex items-center gap-3 px-[17px] py-2.5 text-left aria-pressed:bg-brand/30"
        aria-pressed={user.id === selected?.id}
        onclick={() => select(user)}
      >
        <Avatar />
        <span>
          {user.full_name}<small class="block text-[12px] text-muted">{user.email}</small>
        </span>
      </button>
    {:else}
      <p class="px-[17px] py-2.5 text-muted">No users match.</p>
    {/each}
  </div>
  {#if selected}
    <form
      class="flex flex-col gap-2 p-4"
      aria-label={`Study access for ${selected.full_name}`}
      onsubmit={(event) => {
        event.preventDefault();
        save();
      }}
    >
      <h2 class="text-[18px] font-bold">
        {selected.full_name}
        <small class="ml-2 text-[13px] font-normal text-muted">
          {titleCase(selected.role)} · {isAdmin
            ? 'sees every field'
            : `level ${selected.effective_level}`}
        </small>
      </h2>
      {#if isAdmin}<Notice role="note">Administrators can access every study.</Notice>{/if}
      <StudyChecklist
        {studies}
        bind:granted
        disabled={busy}
        locked={grants.viaRole}
        lockedNote={`via ${titleCase(selected.role)} role`}
        overlapNote="also granted personally"
        allLocked={isAdmin}
      />
      {#if error}<Notice role="alert">{error}</Notice>{/if}
      {#if message}<Notice role="status" tone="success">{message}</Notice>{/if}
      <footer class="mt-auto flex justify-end gap-2 border-t border-[#e5eded] pt-4">
        <Button
          type="button"
          disabled={!changed || busy}
          onclick={() => (granted = [...grants.personal])}
        >
          Cancel
        </Button>
        <Button variant="primary" type="submit" disabled={isAdmin || !changed || busy}>
          {busy ? 'Saving…' : 'Save access'}
        </Button>
      </footer>
    </form>
  {:else}
    <p class="p-4 text-muted">No users yet.</p>
  {/if}
</div>
