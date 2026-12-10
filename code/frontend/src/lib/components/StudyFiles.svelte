<script lang="ts">
  import { messageOf } from '#lib/api/http.ts';
  import { studies, type UploadedFile } from '#lib/api/studies.ts';
  import Button from './Button.svelte';
  import FileDrop from './FileDrop.svelte';
  import Notice from './Notice.svelte';

  let {
    importId,
    files = $bindable(),
    extensions,
    mapped,
    disabled = false,
  }: {
    importId: number;
    files: UploadedFile[];
    extensions: string[];
    mapped: Set<number>;
    disabled?: boolean;
  } = $props();

  let busy = $state(false);
  let error = $state('');
  let progress = $state('');

  async function upload(chosen: File[]) {
    busy = true;
    error = '';
    try {
      for (const [index, file] of chosen.entries()) {
        const prefix =
          chosen.length > 1 ? `Uploading ${index + 1} of ${chosen.length}: ` : 'Uploading ';
        progress = `${prefix}${file.name}…`;
        files = [
          ...files,
          await studies.upload(importId, file, (fraction) => {
            progress = `${prefix}${file.name}… ${Math.round(fraction * 100)}%`;
          }),
        ];
      }
    } catch (failure) {
      error = messageOf(failure);
    } finally {
      busy = false;
      progress = '';
    }
  }

  async function remove(file: UploadedFile) {
    busy = true;
    error = '';
    try {
      await studies.removeFile(importId, file.id);
      files = files.filter((item) => item.id !== file.id);
    } catch (failure) {
      error = messageOf(failure);
    } finally {
      busy = false;
    }
  }

  const size = (bytes: number) =>
    bytes > 1e6 ? `${(bytes / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1e3))} kB`;
</script>

<div class="grid gap-4">
  {#if files.length}
    <ul class="grid gap-2">
      {#each files as file (file.id)}
        <li class="flex items-center gap-3 rounded-lg border border-line bg-white px-4 py-3">
          <span class="flex-1">
            {file.file_name}
            <small class="block text-[12px] text-[#637d85]">{size(file.size_bytes)}</small>
          </span>
          <Button
            variant="danger-link"
            disabled={disabled || busy || mapped.has(file.id)}
            title={mapped.has(file.id) ? 'Remove its mapping first' : undefined}
            onclick={() => remove(file)}
          >
            Remove
          </Button>
        </li>
      {/each}
    </ul>
  {:else}
    <p class="text-[14px] text-[#637d85]">No files uploaded yet.</p>
  {/if}
  <FileDrop
    multiple
    accept={extensions.join(',')}
    hint={`Accepted: ${extensions.join(', ')}. Uploaded files are never replaced.`}
    {disabled}
    {busy}
    {progress}
    onfiles={upload}
  />
  {#if error}<Notice role="alert">{error}</Notice>{/if}
</div>
