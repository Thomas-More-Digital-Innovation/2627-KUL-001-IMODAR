<script lang="ts">
  import { invalidateAll } from '$app/navigation';
  import { auth, type CurrentUser } from '#lib/api/auth.ts';
  import { messageOf } from '#lib/api/http.ts';
  import Button from './Button.svelte';
  import Dialog from './Dialog.svelte';
  import Notice from './Notice.svelte';

  const MAX_BYTES = 2 * 1024 * 1024;
  let { user }: { user: CurrentUser } = $props();
  let input: HTMLInputElement;
  // With the dialog open, null means the photo is being removed.
  let file = $state<File | null>(null);
  let preview = $state('');
  let open = $state(false);
  let busy = $state(false);
  let error = $state('');
  let message = $state('');

  function pick() {
    const chosen = input.files?.[0];
    input.value = ''; // Lets the same file be picked again after a cancel.
    if (!chosen) return;
    message = '';
    error = '';
    if (!['image/png', 'image/jpeg'].includes(chosen.type)) error = 'Choose a JPG or PNG.';
    else if (chosen.size > MAX_BYTES) error = 'The photo must be 2 MB or smaller.';
    if (error) return;
    if (preview) URL.revokeObjectURL(preview);
    file = chosen;
    preview = URL.createObjectURL(chosen);
    open = true;
  }

  function askRemove() {
    message = '';
    error = '';
    file = null;
    open = true;
  }

  async function confirm() {
    busy = true;
    error = '';
    try {
      await (file ? auth.uploadAvatar(file) : auth.removeAvatar());
      await invalidateAll();
      message = file ? 'Profile photo updated.' : 'Profile photo removed.';
      open = false;
    } catch (cause) {
      error = messageOf(cause);
    } finally {
      busy = false;
    }
  }
</script>

<div class="flex items-center gap-4 p-6">
  <img
    class="size-16 rounded-full object-cover"
    src={user.avatar_url ?? '/images/avatar-lg.svg'}
    alt=""
  />
  <div class="grid gap-1.5">
    <div class="flex gap-2">
      <Button type="button" disabled={busy} onclick={() => input.click()}>Change photo</Button>
      {#if user.avatar_url}
        <Button type="button" variant="danger-link" disabled={busy} onclick={askRemove}>
          Remove
        </Button>
      {/if}
    </div>
    <p class="text-muted">JPG or PNG, up to 2 MB.</p>
    {#if message}<Notice role="status">{message}</Notice>{/if}
    {#if error && !open}<Notice role="alert">{error}</Notice>{/if}
  </div>
  <input
    bind:this={input}
    class="hidden"
    type="file"
    accept="image/png,image/jpeg"
    aria-label="Profile photo"
    onchange={pick}
  />
</div>

<Dialog title={file ? 'Change profile photo' : 'Remove profile photo'} bind:open>
  {#if error}<Notice role="alert">{error}</Notice>{/if}
  {#if file}
    <img
      class="size-40 justify-self-center rounded-full object-cover"
      src={preview}
      alt="Your new avatar"
    />
    <p class="text-center text-muted">The photo is cropped to a square.</p>
  {:else}
    <p>Your profile photo will be replaced by the default picture.</p>
  {/if}
  {#snippet actions()}
    <Button variant={file ? 'primary' : 'danger'} disabled={busy} onclick={confirm}>
      {busy ? 'Saving…' : file ? 'Save photo' : 'Remove photo'}
    </Button>
  {/snippet}
</Dialog>
