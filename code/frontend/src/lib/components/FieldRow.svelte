<script lang="ts">
  import { titleCase, visibleTo } from '#lib/access.ts';
  import type { FieldSetting, RoleLevel, StudyField } from '#lib/api/access.ts';
  import LevelSelect from './LevelSelect.svelte';

  let {
    field,
    setting = $bindable(),
    levels,
    disabled,
  }: {
    field: StudyField;
    setting: FieldSetting;
    levels: RoleLevel[];
    disabled: boolean;
  } = $props();
  const seenBy = $derived(
    visibleTo(setting, field.default_level, levels).map(titleCase).join(', '),
  );
</script>

<tr>
  <td>
    <span class="font-semibold">{field.label}</span><small>{field.key}</small>
  </td>
  <td>
    <LevelSelect
      aria-label={`Required level for ${field.label}`}
      bind:value={() => setting.level ?? null, (value) => (setting = { ...setting, level: value })}
      unset={`Default (${field.default_level})`}
      {disabled}
    />
  </td>
  <td>{seenBy}</td>
</tr>
