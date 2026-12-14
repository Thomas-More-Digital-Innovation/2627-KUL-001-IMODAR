<script lang="ts">
  import type { Study } from '#lib/api/client.ts';
  import DataTable from './DataTable.svelte';
  import Notice from './Notice.svelte';
  let { studies, error }: { studies: Study[]; error: string } = $props();
  const count = $derived(`${studies.length} ${studies.length === 1 ? 'study' : 'studies'}`);
</script>

<section class="mx-auto grid w-full max-w-[900px] gap-3" aria-labelledby="studies-heading">
  <h2 id="studies-heading" class="text-[22px] text-ink">Studies you can query</h2>
  {#if error}
    <Notice role="note">The study overview is unavailable: {error}</Notice>
  {:else if studies.length === 0}
    <p class="text-body">No studies with data are available to you yet.</p>
  {:else}
    <DataTable columns={['Study', 'Participants', 'Modalities']} summary={count} selectable={false}>
      {#each studies as study (study.study_id)}
        <tr>
          <td>{study.study_name}<small>{study.study_id}</small></td>
          <td>{study.n_participants}</td>
          <td>{study.modalities || '—'}</td>
        </tr>
      {/each}
    </DataTable>
  {/if}
</section>
