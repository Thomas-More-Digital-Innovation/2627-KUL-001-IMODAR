<script lang="ts">
  import SecurityPanel from '#lib/components/SecurityPanel.svelte';
  import type { PageProps } from './$types';

  let { data }: PageProps = $props();
</script>

<h1 class="sr-only">Security</h1>
<SecurityPanel sessions={data.sessions} sessionsError={data.sessionsError} />
