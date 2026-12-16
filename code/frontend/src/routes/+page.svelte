<script lang="ts">
  import ArrowRight from '@lucide/svelte/icons/arrow-right';
  import { analyses } from '#lib/analyses.svelte.ts';
  import Notice from '#lib/components/Notice.svelte';
  import QuestionBubble from '#lib/components/QuestionBubble.svelte';
  import ResultCard from '#lib/components/ResultCard.svelte';
  import ToggleButton from '#lib/components/ToggleButton.svelte';
  import Workspace from '#lib/components/Workspace.svelte';
  let question = $state('');
  let conversation = $state<HTMLElement>();
  const last = $derived(analyses.active?.turns.at(-1)?.result);
  const placeholder = $derived(
    !analyses.active
      ? 'Ask a question'
      : last?.status === 'clarify'
        ? 'Answer the clarification'
        : 'Ask a follow-up question',
  );

  // Keeps the newest turn in view as follow-ups are asked and answered.
  $effect(() => {
    void [
      analyses.activeId,
      analyses.active?.turns.length,
      analyses.loadingDetail,
      analyses.pending,
    ];
    conversation?.scrollTo({ top: conversation.scrollHeight });
  });

  async function submit(event?: Event) {
    event?.preventDefault();
    if (await analyses.ask(question)) question = '';
  }
</script>

<Workspace title={analyses.active?.title ?? 'New analysis'}>
  <div
    bind:this={conversation}
    class="flex flex-1 flex-col gap-[25px] overflow-y-auto pt-[58px] pr-[25px] pb-[25px] pl-[19px]"
  >
    {#if analyses.loadingDetail}
      <p role="status" class="text-body">Loading analysis…</p>
    {:else if analyses.active}
      {#key analyses.activeId}
        {#each analyses.active.turns as turn, index (index)}
          {#if turn.result}
            <ResultCard result={turn.result} />
          {:else}
            <QuestionBubble question={turn.question} />
            <Notice role="note">
              This result is hidden because your access changed. You can ask the question again.
            </Notice>
          {/if}
        {/each}
      {/key}
    {:else if !analyses.pending}
      <p class="m-auto text-[18px] text-body">
        Ask a clinical question across your studies to start an analysis.
      </p>
    {/if}
    {#if analyses.pending}
      <QuestionBubble question={analyses.pending} />
      <p role="status" class="text-body">
        {analyses.think ? 'Thinking' : 'Analysing'}…
      </p>
    {/if}
    {#if analyses.error}<Notice role="alert">{analyses.error}</Notice>{/if}
  </div>
  <form
    class="mx-[50px] my-3.5 flex flex-col gap-2 rounded-3xl border border-[#cedbdd] bg-white px-4 pt-3 pb-2.5 shadow-[0_12px_35px_#143e451f] has-[textarea:focus-visible]:outline-2 has-[textarea:focus-visible]:outline-link"
    onsubmit={submit}
  >
    <textarea
      class="field-sizing-content max-h-[calc(6lh+0.75rem)] w-full resize-none bg-transparent px-1 py-1.5 leading-6 outline-none [scrollbar-width:thin]"
      rows="1"
      maxlength="2000"
      aria-label="Ask a question"
      {placeholder}
      disabled={analyses.writesDisabled}
      bind:value={question}
      onkeydown={(event) => {
        if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) void submit(event);
      }}></textarea>
    <div class="flex items-center gap-2">
      <ToggleButton
        bind:pressed={analyses.think}
        title="Slower, but better on hard questions"
        disabled={analyses.writesDisabled}
      >
        Thinking
      </ToggleButton>
      <ToggleButton
        bind:pressed={analyses.graphs}
        title="Also draw graphs; takes longer"
        disabled={analyses.writesDisabled}
      >
        Graphs
      </ToggleButton>
      <button
        class="ml-auto grid size-9 place-items-center rounded-full bg-action disabled:opacity-40"
        aria-label="Submit question"
        disabled={analyses.writesDisabled || !question.trim()}
      >
        <ArrowRight class="size-5 text-white" aria-hidden="true" />
      </button>
    </div>
  </form>
</Workspace>
