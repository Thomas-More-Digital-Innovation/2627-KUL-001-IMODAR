<script lang="ts">
  import { analyses } from '#lib/analyses.svelte.ts';
  import Notice from '#lib/components/Notice.svelte';
  import QuestionBubble from '#lib/components/QuestionBubble.svelte';
  import ResultCard from '#lib/components/ResultCard.svelte';
  import Sidebar from '#lib/components/Sidebar.svelte';
  import StudyOverview from '#lib/components/StudyOverview.svelte';
  import ToggleButton from '#lib/components/ToggleButton.svelte';
  import type { PageProps } from './$types';
  let { data }: PageProps = $props();
  let question = $state('');
  let conversation = $state<HTMLElement>();
  const last = $derived(analyses.active?.results.at(-1));
  const placeholder = $derived(
    !last
      ? 'Ask a question'
      : last.status === 'clarify'
        ? 'Answer the clarification'
        : 'Ask a follow-up question',
  );

  // Keeps the newest turn in view as follow-ups are asked and answered.
  $effect(() => {
    void [analyses.activeId, analyses.active?.results.length, analyses.pending];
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
      {#each analyses.active?.results ?? [] as result, index (index)}<ResultCard {result} />{/each}
      {#if !analyses.active && !analyses.pending}
        <div class="my-auto grid gap-8">
          <p class="text-center text-[18px] text-body">
            Ask a clinical question across your studies to start an analysis.
          </p>
          <StudyOverview studies={data.studies} error={data.studiesError} />
        </div>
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
        disabled={!!analyses.pending}
        bind:value={question}
        onkeydown={(event) => {
          if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) void submit(event);
        }}></textarea>
      <ToggleButton
        bind:pressed={analyses.think}
        title="Slower, but better on hard questions"
        disabled={!!analyses.pending}
      >
        Thinking
      </ToggleButton>
      <ToggleButton
        bind:pressed={analyses.graphs}
        title="Also draw graphs; takes longer"
        disabled={!!analyses.pending}
      >
        Graphs
      </ToggleButton>
      <button
        class="grid size-11 place-items-center rounded-xl bg-action"
        aria-label="Submit question"
        disabled={!!analyses.pending || !question.trim()}
      >
        <img src="/images/submit.svg" alt="" />
      </button>
    </form>
  </main>
</div>
