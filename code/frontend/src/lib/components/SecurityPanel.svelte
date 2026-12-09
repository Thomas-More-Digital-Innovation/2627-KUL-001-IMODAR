<script lang="ts">
  import { auth, type ActiveSession } from '#lib/api/auth.ts';
  import { messageOf } from '#lib/api/http.ts';
  import { describeDevice } from '#lib/device.ts';

  import Button from './Button.svelte';
  import Card from './Card.svelte';
  import Dialog from './Dialog.svelte';
  import Field from './Field.svelte';
  import Notice from './Notice.svelte';

  type Confirmation = {
    title: string;
    text: string;
    label: string;
    danger: boolean;
    success: string;
    run: () => Promise<void>;
  };

  let current = $state('');
  let next = $state('');
  let repeat = $state('');
  let busy = $state(false);
  let message = $state('');
  let error = $state('');
  let sessions = $state<ActiveSession[] | null>(null);
  let sessionsError = $state('');
  let pending = $state<Confirmation | null>(null);
  let dialogOpen = $state(false);
  let dialogError = $state('');

  const others = $derived(sessions?.filter((session) => !session.current) ?? []);
  const date = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });

  async function loadSessions() {
    try {
      sessions = (await auth.sessions()).sessions;
      sessionsError = '';
    } catch (cause) {
      sessionsError = messageOf(cause);
    }
  }

  $effect(() => {
    void loadSessions();
  });

  function ask(confirmation: Confirmation) {
    pending = confirmation;
    message = '';
    error = '';
    dialogError = '';
    dialogOpen = true;
  }

  async function confirm() {
    if (!pending) return;
    busy = true;
    dialogError = '';
    try {
      await pending.run();
      message = pending.success;
      dialogOpen = false;
      await loadSessions();
    } catch (cause) {
      dialogError = messageOf(cause);
    } finally {
      busy = false;
    }
  }

  function changePassword(event: SubmitEvent) {
    event.preventDefault();
    if (next !== repeat) {
      message = '';
      error = 'The new passwords do not match.';
      return;
    }
    ask({
      title: 'Change password',
      text: 'Your password will change and every other device will be signed out.',
      label: 'Change password',
      danger: false,
      success: 'Password updated. Other devices were signed out.',
      run: async () => {
        await auth.changePassword({ current_password: current, new_password: next });
        current = next = repeat = '';
      },
    });
  }

  function signOut(session: ActiveSession) {
    ask({
      title: 'Sign out device',
      text: `${describeDevice(session.user_agent)}, signed in ${date.format(new Date(session.created_at))}, will be signed out.`,
      label: 'Sign out',
      danger: true,
      success: 'The device was signed out.',
      run: () => auth.revokeSession(session.id),
    });
  }

  function signOutOthers() {
    const count = others.length;
    ask({
      title: 'Sign out other devices',
      text: `${count} other ${count === 1 ? 'device' : 'devices'} will be signed out. This device stays signed in.`,
      label: 'Sign out others',
      danger: true,
      success: 'Other devices were signed out.',
      run: auth.revokeOthers,
    });
  }
</script>

<div class="grid gap-6 font-sans">
  {#if message}<Notice role="status">{message}</Notice>{/if}
  {#if error}<Notice role="alert">{error}</Notice>{/if}
  <Card class="rounded-2xl shadow-[0_1px_3px_#0000001a]">
    <h2 class="px-6 py-[22px] text-[18px]">Password &amp; authentication</h2>
    <form class="grid grid-cols-2 gap-5 border-t border-[#e5eded] p-6" onsubmit={changePassword}>
      <Field label="Current password" class="col-span-full">
        <input
          type="password"
          autocomplete="current-password"
          maxlength="128"
          placeholder="Enter current password"
          required
          bind:value={current}
        />
      </Field>
      <Field label="New password">
        <input
          type="password"
          autocomplete="new-password"
          minlength="12"
          maxlength="128"
          placeholder="At least 12 characters"
          required
          bind:value={next}
        />
      </Field>
      <Field label="Confirm password">
        <input
          type="password"
          autocomplete="new-password"
          placeholder="Repeat new password"
          required
          bind:value={repeat}
        />
      </Field>
      <Button variant="primary" class="col-start-2 justify-self-end" disabled={busy}>
        Update password
      </Button>
    </form>
  </Card>
  <Card
    class="flex items-center justify-between rounded-2xl py-3 pr-6 shadow-[0_1px_3px_#0000001a]"
  >
    <h2 class="px-6 py-[22px] text-[18px]">Two-factor authentication</h2>
    <span class="mt-1 text-muted">On · required for every account</span>
  </Card>
  <Card class="rounded-2xl p-6 shadow-[0_1px_3px_#0000001a]">
    <div class="flex items-center justify-between">
      <div>
        <h2 class="text-[18px]">Active sessions</h2>
        <p class="mt-1 text-muted">Devices currently signed in to your account.</p>
      </div>
      <Button
        variant="danger-outline"
        disabled={busy || others.length === 0}
        onclick={signOutOthers}
      >
        Sign out others
      </Button>
    </div>
    {#if sessionsError}
      <div class="mt-5"><Notice role="alert">{sessionsError}</Notice></div>
    {:else if !sessions}
      <p class="mt-5 text-muted">Loading sessions…</p>
    {:else}
      <ul class="mt-5 grid gap-3">
        {#each sessions as session (session.id)}
          <li class="flex items-center justify-between gap-4 rounded-xl bg-[#f4f8f8] p-4">
            <div>
              {describeDevice(session.user_agent)}
              {#if session.current}<span class="text-brand">· This device</span>{/if}
              <p class="mt-1 text-muted">
                Signed in {date.format(new Date(session.created_at))} · Expires {date.format(
                  new Date(session.expires_at),
                )}
              </p>
            </div>
            {#if !session.current}
              <Button
                variant="danger-link"
                disabled={busy}
                aria-label="Sign out {describeDevice(session.user_agent)}"
                onclick={() => signOut(session)}
              >
                Sign out
              </Button>
            {/if}
          </li>
        {/each}
      </ul>
    {/if}
  </Card>
</div>

<Dialog title={pending?.title ?? ''} bind:open={dialogOpen}>
  {#if dialogError}<Notice role="alert">{dialogError}</Notice>{/if}
  <p>{pending?.text}</p>
  {#snippet actions()}
    <Button variant={pending?.danger ? 'danger' : 'primary'} disabled={busy} onclick={confirm}>
      {busy ? 'Working…' : pending?.label}
    </Button>
  {/snippet}
</Dialog>
