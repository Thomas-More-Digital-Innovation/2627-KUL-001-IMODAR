<script lang="ts">
  import { invalidateAll } from '$app/navigation';
  import { page } from '$app/state';
  import { auth, type CurrentUser } from '#lib/api/auth.ts';
  import { messageOf } from '#lib/api/http.ts';
  import Button from '#lib/components/Button.svelte';
  import Card from '#lib/components/Card.svelte';
  import Dialog from '#lib/components/Dialog.svelte';
  import Field from '#lib/components/Field.svelte';
  import Notice from '#lib/components/Notice.svelte';
  import ProfilePhoto from '#lib/components/ProfilePhoto.svelte';

  // The root layout redirects to /login when there is no user.
  const user = $derived(page.data.user as CurrentUser);
  let fullName = $state(page.data.user?.full_name ?? '');
  let email = $state(page.data.user?.email ?? '');
  let password = $state('');
  let confirmOpen = $state(false);
  let busy = $state(false);
  let message = $state('');
  let error = $state('');

  const emailChanged = $derived(email.trim().toLowerCase() !== user.email.toLowerCase());
  const changes = $derived(
    [
      fullName.trim() !== user.full_name && ['Full name', user.full_name, fullName.trim()],
      emailChanged && ['Email address', user.email, email.trim().toLowerCase()],
    ].filter((change) => change !== false),
  );

  function review(event: SubmitEvent) {
    event.preventDefault();
    password = '';
    error = '';
    message = '';
    confirmOpen = true;
  }

  async function save(event: SubmitEvent) {
    event.preventDefault();
    busy = true;
    error = '';
    try {
      const updated = await auth.updateProfile({
        full_name: fullName,
        email,
        current_password: emailChanged ? password : null,
      });
      await invalidateAll();
      ({ full_name: fullName, email } = updated);
      confirmOpen = false;
      message = 'Profile updated.';
    } catch (cause) {
      error = messageOf(cause);
    } finally {
      busy = false;
      password = '';
    }
  }
</script>

<div class="grid gap-4">
  {#if message}<Notice role="status">{message}</Notice>{/if}
  <Card class="rounded-2xl shadow-[0_1px_3px_#0000001a]">
    <header class="border-b border-[#e5eded] p-6">
      <h1 class="text-[18px]">Profile information</h1>
      <p class="mt-1.5 text-muted">Update how you appear across the workspace.</p>
    </header>
    <ProfilePhoto {user} />
    <form class="grid grid-cols-2 gap-5 p-6 pt-0" onsubmit={review}>
      <Field label="Full name">
        <input autocomplete="name" maxlength="200" required bind:value={fullName} />
      </Field>
      <dl class="grid gap-2 text-[14px]">
        <dt>Role</dt>
        <dd class="flex h-12 items-center text-[16px] capitalize">{user.role}</dd>
      </dl>
      <Field label="Email address" class="col-span-full">
        <input type="email" autocomplete="email" maxlength="320" required bind:value={email} />
      </Field>
      <Button
        variant="primary"
        class="col-start-2 justify-self-end"
        disabled={busy || changes.length === 0}
      >
        Save changes
      </Button>
    </form>
  </Card>
</div>

<Dialog title="Confirm changes" bind:open={confirmOpen}>
  <form id="confirm-profile" class="grid gap-5" onsubmit={save}>
    {#if error}<Notice role="alert">{error}</Notice>{/if}
    <dl class="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2">
      {#each changes as [label, before, after] (label)}
        <dt class="font-semibold">{label}</dt>
        <dd class="break-all">{before} → {after}</dd>
      {/each}
    </dl>
    {#if emailChanged}
      <Field label="Current password" hint="Required to change your email address.">
        <input
          type="password"
          autocomplete="current-password"
          maxlength="128"
          required
          bind:value={password}
        />
      </Field>
    {/if}
  </form>
  {#snippet actions()}
    <Button variant="primary" type="submit" form="confirm-profile" disabled={busy}>
      {busy ? 'Saving…' : 'Confirm'}
    </Button>
  {/snippet}
</Dialog>
