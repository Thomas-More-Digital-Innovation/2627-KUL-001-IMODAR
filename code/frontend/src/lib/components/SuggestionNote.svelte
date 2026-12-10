<script lang="ts">
  import type { MappingNote } from '#lib/api/studies.ts';

  let { note }: { note: MappingNote } = $props();
  const sources: Record<MappingNote['source'], string> = {
    memory: 'an earlier import',
    rules: 'rules',
    lexical: 'name match',
    embedding: 'meaning match',
    llm: 'model review',
  };
  const check = $derived(note.confidence < 0.6);
</script>

<p class="flex flex-wrap items-center gap-2 text-[12px] text-[#637d85]">
  <span
    class={[
      'rounded-[10px] px-2.5 py-0.5 font-semibold',
      check ? 'bg-warning-tint text-warning' : 'bg-tint text-brand',
    ]}
  >
    {check ? 'Check' : 'Suggested'} · {Math.round(note.confidence * 100)}%
  </span>
  <span>From {sources[note.source]}: {note.reason}</span>
</p>
