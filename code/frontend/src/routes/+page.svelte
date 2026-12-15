<script lang="ts">
  import { onMount } from 'svelte';
  import { analyses } from '#lib/analyses.svelte.ts';
  import Notice from '#lib/components/Notice.svelte';
  import QuestionBubble from '#lib/components/QuestionBubble.svelte';
  import ResultCard from '#lib/components/ResultCard.svelte';
  import Sidebar from '#lib/components/Sidebar.svelte';
  import ToggleButton from '#lib/components/ToggleButton.svelte';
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

  onMount(() => void analyses.load());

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

<div class="flex h-screen">
  <Sidebar />
  <main class="flex min-w-0 flex-1 flex-col">
    <header class="min-h-[72px] border border-[#adadad] bg-white px-[22px] py-5">
      <h1 class="truncate text-[26.5px]">{analyses.active?.title ?? 'New analysis'}</h1>
    </header>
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
      class="mx-[50px] my-3.5 flex gap-2 rounded-2xl border border-[#cedbdd] bg-white p-2 shadow-[0_12px_35px_#143e451f] has-[textarea:focus-visible]:outline-2 has-[textarea:focus-visible]:outline-link"
      onsubmit={submit}
    >
      <textarea
        class="min-w-0 flex-1 resize-none p-3 outline-none"
        rows="1"
        maxlength="2000"
        aria-label="Ask a question"
        {placeholder}
        disabled={analyses.writesDisabled}
        bind:value={question}
        onkeydown={(event) => {
          if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) void submit(event);
        }}></textarea>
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
        class="grid size-11 place-items-center rounded-xl bg-action"
        aria-label="Submit question"
        disabled={analyses.writesDisabled || !question.trim()}
      >
        <img src="/images/submit.svg" alt="" />
      </button>
    </form>
  </main>
</div>
