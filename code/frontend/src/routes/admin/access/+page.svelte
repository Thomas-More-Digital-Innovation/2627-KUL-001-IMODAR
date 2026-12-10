<script lang="ts">
  import Card from '#lib/components/Card.svelte';
  import FieldSensitivity from '#lib/components/FieldSensitivity.svelte';
  import Notice from '#lib/components/Notice.svelte';
  import RoleStudyAccess from '#lib/components/RoleStudyAccess.svelte';
  import StudyAccess from '#lib/components/StudyAccess.svelte';
  import type { PageProps } from './$types';

  let { data }: PageProps = $props();
  const tabs = [
    { id: 'studies', label: 'Study access' },
    { id: 'roles', label: 'User types' },
    { id: 'fields', label: 'Data visibility' },
  ] as const;
  let tab = $state<(typeof tabs)[number]['id']>('studies');
</script>

{#if data.error}<Notice role="alert">{data.error}</Notice>{/if}
<Card class="overflow-hidden rounded-[23px] font-sans shadow-[0_1px_3px_#0000001a]">
  <div class="flex flex-wrap items-center gap-6 border-b border-[#e5eded] px-[22px]">
    <h1 class="mr-auto py-[22px] text-[26px]">Users &amp; Resources access</h1>
    <div role="tablist" class="flex gap-2 self-stretch">
      {#each tabs as entry (entry.id)}
        <button
          role="tab"
          id={`tab-${entry.id}`}
          aria-selected={tab === entry.id}
          aria-controls={`panel-${entry.id}`}
          class="border-b-3 border-transparent px-3 font-semibold text-muted aria-selected:border-brand aria-selected:text-brand"
          onclick={() => (tab = entry.id)}
        >
          {entry.label}
        </button>
      {/each}
    </div>
  </div>
  <!-- All panels stay mounted so unsaved edits survive switching tabs. -->
  <div role="tabpanel" id="panel-studies" aria-labelledby="tab-studies" hidden={tab !== 'studies'}>
    <StudyAccess users={data.users} studies={data.studies} />
  </div>
  <div role="tabpanel" id="panel-roles" aria-labelledby="tab-roles" hidden={tab !== 'roles'}>
    <RoleStudyAccess roleStudies={data.roleStudies} studies={data.studies} />
  </div>
  <div role="tabpanel" id="panel-fields" aria-labelledby="tab-fields" hidden={tab !== 'fields'}>
    <FieldSensitivity studies={data.studies} levels={data.levels} />
  </div>
</Card>
