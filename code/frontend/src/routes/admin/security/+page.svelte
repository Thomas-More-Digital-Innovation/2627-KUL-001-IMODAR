<script lang="ts">
  import PageHead from '#lib/components/PageHead.svelte';
  import SecurityPanel from '#lib/components/SecurityPanel.svelte';
  import type { PageProps } from './$types';

  let { data }: PageProps = $props();
</script>

<PageHead title="Security" />
<SecurityPanel sessions={data.sessions} sessionsError={data.sessionsError} />
