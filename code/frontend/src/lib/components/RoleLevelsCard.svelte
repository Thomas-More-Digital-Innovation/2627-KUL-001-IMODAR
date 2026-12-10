<script lang="ts">
  import { invalidateAll } from '$app/navigation';
  import { roles, titleCase } from '#lib/access.ts';
  import { access, type RoleLevel } from '#lib/api/access.ts';
  import { messageOf } from '#lib/api/http.ts';
  import Button from './Button.svelte';
  import Card from './Card.svelte';
  import Field from './Field.svelte';
  import LevelSelect from './LevelSelect.svelte';
  import Notice from './Notice.svelte';

  let { levels }: { levels: RoleLevel[] } = $props();
  const levelOf = (role: string) => levels.find((entry) => entry.role === role)?.level ?? 1;
  let draft = $derived(roles.map((role) => ({ role, level: levelOf(role) })));
  const changed = $derived(draft.some((entry) => entry.level !== levelOf(entry.role)));
  let busy = $state(false);
  let error = $state('');
  let message = $state('');

  async function save() {
    busy = true;
    error = '';
    message = '';
    try {
      await access.setRoleLevels(draft);
      await invalidateAll();
      message = 'Role access levels saved.';
    } catch (failure) {
      error = messageOf(failure);
    } finally {
      busy = false;
    }
  }
</script>

<Card
  class="grid grid-cols-[2fr_1fr_1fr_1fr] items-end gap-4 rounded-2xl px-6 py-5 shadow-[0_1px_3px_#0000001a]"
>
  <h2 class="self-start text-[16px] font-bold">Role access levels</h2>
  {#each draft as entry (entry.role)}
    <Field label={titleCase(entry.role)}>
      <LevelSelect bind:value={entry.level} disabled={busy || entry.role === 'admin'} />
    </Field>
  {/each}
  <p class="col-span-3 text-[12px]">
    Inside a study, every column, variable and data modality has a required level from 1 to 6. Users
    see the fields at or below their role’s level, unless they have a personal level. Administrators
    always see everything.
  </p>
  <Button variant="primary" disabled={!changed || busy} onclick={save}>
    {busy ? 'Saving…' : 'Save levels'}
  </Button>
  {#if error}<div class="col-span-full"><Notice role="alert">{error}</Notice></div>{/if}
  {#if message}
    <div class="col-span-full"><Notice role="status" tone="success">{message}</Notice></div>
  {/if}
</Card>
