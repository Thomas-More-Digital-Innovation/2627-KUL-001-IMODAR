<script lang="ts">
  import { restrictedRoles } from '#lib/access.ts';
  import type { Role, RoleStudies } from '#lib/api/access.ts';
  import type { AdminStudy } from '#lib/api/studies.ts';
  import Notice from './Notice.svelte';
  import RoleStudyCard from './RoleStudyCard.svelte';

  let { roleStudies, studies }: { roleStudies: RoleStudies[]; studies: AdminStudy[] } = $props();
  const idsFor = (role: Role) => roleStudies.find((entry) => entry.role === role)?.study_ids ?? [];
</script>

<div class="grid gap-4 p-4">
  <Notice role="note">Administrators always have every study.</Notice>
  <div class="grid gap-4 lg:grid-cols-2">
    {#each restrictedRoles as role (role)}
      <RoleStudyCard {role} studyIds={idsFor(role)} {studies} />
    {/each}
  </div>
</div>
