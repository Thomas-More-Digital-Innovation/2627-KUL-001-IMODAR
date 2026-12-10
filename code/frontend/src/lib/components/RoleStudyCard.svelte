<script lang="ts">
  import { invalidateAll } from '$app/navigation';
  import { sameIds, titleCase } from '#lib/access.ts';
  import { access, type Role } from '#lib/api/access.ts';
  import { messageOf } from '#lib/api/http.ts';
  import type { AdminStudy } from '#lib/api/studies.ts';
  import Button from './Button.svelte';
  import Card from './Card.svelte';
  import Notice from './Notice.svelte';
  import StudyChecklist from './StudyChecklist.svelte';

  let {
    role,
    studyIds,
    studies,
  }: {
    role: Role;
    studyIds: string[];
    studies: AdminStudy[];
  } = $props();
  let granted = $derived([...studyIds]);
  const changed = $derived(!sameIds(granted, studyIds));
  let busy = $state(false);
  let error = $state('');
  let message = $state('');

  function cancel() {
    granted = [...studyIds];
    error = '';
    message = '';
  }

  async function save() {
    busy = true;
    error = '';
    message = '';
    try {
      await access.setRoleStudies(role, granted);
      await invalidateAll();
      message = `Study access saved for ${titleCase(role)}.`;
    } catch (failure) {
      error = messageOf(failure);
    } finally {
      busy = false;
    }
  }
</script>

<Card as="section" aria-labelledby={`role-studies-${role}`} class="flex flex-col rounded-2xl p-5">
  <form
    class="flex flex-1 flex-col gap-2"
    aria-labelledby={`role-studies-${role}`}
    onsubmit={(event) => {
      event.preventDefault();
      save();
    }}
  >
    <h2 id={`role-studies-${role}`} class="text-[18px] font-bold">{titleCase(role)}</h2>
    <StudyChecklist
      {studies}
      bind:granted
      disabled={busy}
      searchLabel={`Search ${titleCase(role)} studies`}
    />
    {#if error}<Notice role="alert">{error}</Notice>{/if}
    {#if message}<Notice role="status" tone="success">{message}</Notice>{/if}
    <footer class="mt-auto flex justify-end gap-2 border-t border-[#e5eded] pt-4">
      <Button type="button" disabled={!changed || busy} onclick={cancel}>Cancel</Button>
      <Button variant="primary" type="submit" disabled={!changed || busy}>
        {busy ? 'Saving…' : 'Save'}
      </Button>
    </footer>
  </form>
</Card>
