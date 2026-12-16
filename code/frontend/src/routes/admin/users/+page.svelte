<script lang="ts">
  import Avatar from '#lib/components/Avatar.svelte';
  import { roles, titleCase } from '#lib/access.ts';
  import type { ManagedUser } from '#lib/api/access.ts';
  import Badge from '#lib/components/Badge.svelte';
  import Button from '#lib/components/Button.svelte';
  import DataTable from '#lib/components/DataTable.svelte';
  import FilterBar from '#lib/components/FilterBar.svelte';
  import Notice from '#lib/components/Notice.svelte';
  import PageHead from '#lib/components/PageHead.svelte';
  import RoleLevelsCard from '#lib/components/RoleLevelsCard.svelte';
  import UserEditDialog from '#lib/components/UserEditDialog.svelte';
  import { downloadCsv } from '#lib/csv.ts';
  import type { PageProps } from './$types';

  let { data }: PageProps = $props();
  let search = $state('');
  let role = $state('');
  let status = $state('');
  let editOpen = $state(false);
  let editing = $state<ManagedUser | null>(null);
  const statuses = ['invited', 'active', 'suspended'];
  const visible = $derived(
    data.users.filter(
      (user) =>
        `${user.full_name} ${user.email}`.toLowerCase().includes(search.toLowerCase()) &&
        (!role || user.role === role) &&
        (!status || user.status === status),
    ),
  );
  const levelText = (user: ManagedUser) =>
    user.role === 'admin'
      ? 'Everything'
      : `Level ${user.effective_level}${user.access_level === null ? '' : ' (personal)'}`;
  const studiesText = (user: ManagedUser) =>
    user.role === 'admin' ? 'All studies' : String(user.study_ids.length);
</script>

<PageHead title="Users">
  <Button
    disabled={!visible.length}
    onclick={() =>
      downloadCsv(
        'users.csv',
        ['Name', 'Email', 'Role', 'Status', 'Access level'],
        visible.map((user) => [
          user.full_name,
          user.email,
          user.role,
          user.status,
          user.effective_level,
        ]),
      )}
  >
    Export CSV
  </Button>
</PageHead>
{#if data.error}<Notice role="alert">{data.error}</Notice>{/if}
<FilterBar>
  <input
    type="search"
    aria-label="Search users"
    placeholder="Search by name or email"
    bind:value={search}
  />
  <select aria-label="Filter by role" bind:value={role}>
    <option value="">All roles</option>
    {#each roles as option (option)}<option value={option}>{titleCase(option)}</option>{/each}
  </select>
  <select aria-label="Filter by status" bind:value={status}>
    <option value="">All statuses</option>
    {#each statuses as option (option)}<option value={option}>{titleCase(option)}</option>{/each}
  </select>
  <button
    onclick={() => {
      search = '';
      role = '';
      status = '';
    }}
  >
    Clear filters
  </button>
</FilterBar>
<DataTable
  columns={['User', 'Role', 'Status', 'Access level', 'Studies', 'Actions']}
  summary={`Showing ${visible.length} of ${data.users.length} users`}
  selectable={false}
>
  {#each visible as user (user.id)}
    <tr>
      <td>
        <div class="flex items-center gap-[18px] text-[16px] font-semibold">
          <Avatar />
          <div>{user.full_name}<small>{user.email}</small></div>
        </div>
      </td>
      <td>{titleCase(user.role)}</td>
      <td><Badge status={titleCase(user.status)} /></td>
      <td>{levelText(user)}</td>
      <td>{studiesText(user)}</td>
      <td>
        <Button
          aria-label={`Edit ${user.email}`}
          onclick={() => {
            editing = user;
            editOpen = true;
          }}
        >
          Edit
        </Button>
      </td>
    </tr>
  {/each}
</DataTable>
<RoleLevelsCard levels={data.levels} />

{#if editing}<UserEditDialog user={editing} levels={data.levels} bind:open={editOpen} />{/if}
