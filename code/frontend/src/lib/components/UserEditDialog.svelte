<script lang="ts">
  import { invalidateAll } from '$app/navigation';
  import { roles, titleCase } from '#lib/access.ts';
  import { access, type ManagedUser, type RoleLevel, type UserStatus } from '#lib/api/access.ts';
  import { ApiError, messageOf } from '#lib/api/http.ts';
  import Button from './Button.svelte';
  import Dialog from './Dialog.svelte';
  import Field from './Field.svelte';
  import LevelSelect from './LevelSelect.svelte';
  import Notice from './Notice.svelte';

  let {
    user,
    levels,
    open = $bindable(false),
  }: { user: ManagedUser; levels: RoleLevel[]; open: boolean } = $props();
  const statuses: UserStatus[] = ['invited', 'active', 'suspended'];
  let role = $derived(user.role);
  let status = $derived(user.status);
  let level = $derived(user.access_level);
  let busy = $state(false);
  let error = $state('');
  const isAdmin = $derived(role === 'admin');
  const roleLevel = $derived(levels.find((entry) => entry.role === role)?.level);

  // Reopening discards edits that were cancelled before.
  $effect(() => {
    if (!open) return;
    role = user.role;
    status = user.status;
    level = user.access_level;
    error = '';
  });

  async function save() {
    busy = true;
    error = '';
    try {
      await access.updateUser(user.id, { role, status, access_level: isAdmin ? null : level });
      await invalidateAll();
      open = false;
    } catch (failure) {
      error =
        failure instanceof ApiError && failure.status === 409
          ? 'At least one active administrator must remain. Make someone else an administrator first.'
          : messageOf(failure);
    } finally {
      busy = false;
    }
  }
</script>

<Dialog title="Edit user" bind:open>
  <p class="text-[16px] font-semibold">
    {user.full_name}<small class="block text-[13px] font-normal text-muted">{user.email}</small>
  </p>
  <Field label="Role" hint="Choose the lowest level of access this person needs.">
    <select bind:value={role} disabled={busy}>
      {#each roles as option (option)}<option value={option}>{titleCase(option)}</option>{/each}
    </select>
  </Field>
  <Field label="Status">
    <select bind:value={status} disabled={busy}>
      {#each statuses as option (option)}<option value={option}>{titleCase(option)}</option>{/each}
    </select>
  </Field>
  <Field
    label="Access level"
    hint="Sets which field sensitivity levels this person sees. Administrators see everything."
  >
    <LevelSelect
      bind:value={
        () => (isAdmin ? null : level),
        (next) => {
          level = next;
        }
      }
      unset={isAdmin ? 'Full access' : `Follow role${roleLevel ? ` (level ${roleLevel})` : ''}`}
      disabled={busy || isAdmin}
    />
  </Field>
  {#if error}<Notice role="alert">{error}</Notice>{/if}
  {#snippet actions()}
    <Button variant="primary" disabled={busy} onclick={save}>
      {busy ? 'Saving…' : 'Save changes'}
    </Button>
  {/snippet}
</Dialog>
