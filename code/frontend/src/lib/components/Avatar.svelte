<script lang="ts">
  import CircleUserRound from '@lucide/svelte/icons/circle-user-round';
  let { url = null, class: extra = 'size-[41px]' }: { url?: string | null; class?: string } =
    $props();
</script>

{#if url}
  <img class={['shrink-0 rounded-full object-cover', extra]} src={url} alt="" />
{:else}
  <CircleUserRound class={['shrink-0 text-muted', extra]} strokeWidth={1.25} aria-hidden="true" />
{/if}
