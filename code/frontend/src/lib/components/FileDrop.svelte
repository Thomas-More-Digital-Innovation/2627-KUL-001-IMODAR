<script lang="ts">
  import LoaderCircle from '@lucide/svelte/icons/loader-circle';
  import Button from './Button.svelte';

  let {
    label = 'Upload files',
    accept,
    multiple = false,
    hint,
    disabled = false,
    busy = false,
    progress = '',
    onfiles,
  }: {
    label?: string;
    accept: string;
    multiple?: boolean;
    hint?: string;
    disabled?: boolean;
    busy?: boolean;
    /** Shown with a spinner while busy, for example "Uploading x… 40%". */
    progress?: string;
    onfiles: (files: File[]) => void;
  } = $props();

  let dragging = $state(false);
  let input: HTMLInputElement;
  const blocked = $derived(disabled || busy);

  function take(list: FileList | null | undefined) {
    if (!list?.length || blocked) return;
    onfiles(multiple ? [...list] : [list[0]]);
    input.value = '';
  }
</script>

<div
  role="group"
  aria-label="Upload area"
  class={[
    'grid justify-items-center gap-3 rounded-xl border-2 border-dashed px-6 py-8 text-center',
    dragging ? 'border-action bg-tint' : 'border-field bg-[#f8fafb]',
    disabled && 'opacity-60',
  ]}
  ondragover={(event) => {
    event.preventDefault();
    dragging = !blocked;
  }}
  ondragleave={() => (dragging = false)}
  ondrop={(event) => {
    event.preventDefault();
    dragging = false;
    take(event.dataTransfer?.files);
  }}
>
  <!-- Hidden: the button below is the one control screen readers and keyboards reach. -->
  <input
    bind:this={input}
    class="hidden"
    type="file"
    {multiple}
    {accept}
    tabindex="-1"
    aria-hidden="true"
    disabled={blocked}
    onchange={(event) => take(event.currentTarget.files)}
  />
  <Button variant="primary" disabled={blocked} onclick={() => input.click()}>
    {busy ? 'Uploading…' : label}
  </Button>
  <p class="text-[14px]">or drag {multiple ? 'files' : 'the file'} here</p>
  {#if hint}<small class="text-[12px] text-[#637d85]">{hint}</small>{/if}
  {#if busy && progress}
    <p role="status" class="flex items-center gap-2 text-[14px] font-semibold">
      <LoaderCircle class="size-4 shrink-0 animate-spin text-action" aria-hidden="true" />
      {progress}
    </p>
  {/if}
</div>
