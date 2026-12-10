<script lang="ts">
  import type { DryRun } from '#lib/api/studies.ts';
  import Button from './Button.svelte';

  type Line = DryRun['log'][number];
  let {
    report,
    describe = (line) => line.file_name,
    onlocate,
  }: {
    report: Pick<DryRun, 'counts' | 'errors' | 'warnings'> & { log?: DryRun['log'] };
    /** Names the file mapping a line belongs to, such as "clinical.xlsx (Clinical sheet)". */
    describe?: (line: Line) => string;
    /** Scrolls to where the line points; omitted when there is no mapping to show. */
    onlocate?: (line: Line) => void;
  } = $props();

  const tones = { ERROR: 'text-danger', WARN: 'text-warning', INFO: 'text-[#637d85]' };
  const errors = $derived(report.log?.filter((line) => line.level === 'ERROR') ?? []);
  const where = (line: Line) =>
    [describe(line), line.item ?? (line.option ? `setting “${line.option}”` : null)]
      .filter(Boolean)
      .join(' › ');
</script>

<div class="grid gap-4 text-[14px]">
  {#if errors.length}
    <section
      role="alert"
      aria-labelledby="dry-run-errors"
      class="grid gap-3 rounded-xl border border-[#e0b9b9] bg-[#fbecec] p-4"
    >
      <h3 id="dry-run-errors" class="font-bold text-danger">
        {errors.length === 1 ? '1 error blocks' : `${errors.length} errors block`} the import
      </h3>
      <ul class="grid gap-2">
        {#each errors as line, index (index)}
          <li class="flex flex-wrap items-start gap-x-3 gap-y-1 rounded-lg bg-white px-3 py-2">
            <span class="min-w-0 flex-1">
              <strong class="block">{where(line)}</strong>
              {line.message}
            </span>
            {#if onlocate && line.entry != null}
              <Button variant="link" onclick={() => onlocate(line)}>Show in mapping</Button>
            {/if}
          </li>
        {/each}
      </ul>
    </section>
  {/if}
  <p>
    <strong class={report.errors ? 'text-danger' : ''}>{report.errors} errors</strong>,
    {report.warnings} warnings
  </p>
  <dl class="grid grid-cols-[repeat(auto-fill,minmax(200px,1fr))] gap-2">
    {#each Object.entries(report.counts) as [table, count] (table)}
      <div class="rounded-lg border border-line bg-white px-3 py-2">
        <dt class="text-[12px] text-[#637d85]">{table}</dt>
        <dd class="text-[18px] font-bold">{count}</dd>
      </div>
    {/each}
  </dl>
  {#if report.log?.length}
    <details>
      <summary class="cursor-pointer font-semibold text-brand">
        Full ingest log ({report.log.length})
      </summary>
      <ul class="mt-2 grid gap-1">
        {#each report.log as line, index (index)}
          <li>
            <span class={['font-semibold', tones[line.level]]}>{line.level}</span>
            {where(line)}: {line.message}
          </li>
        {/each}
      </ul>
    </details>
  {/if}
</div>
