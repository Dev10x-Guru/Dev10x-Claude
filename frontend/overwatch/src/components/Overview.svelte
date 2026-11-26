<script lang="ts">
  import AnswerDock from "./AnswerDock.svelte";
  import StatusMark from "./StatusMark.svelte";
  import { ago, displayName } from "../lib/format";
  import {
    ALL_PROJECTS,
    STATE_FILTERS,
    byUrgency,
    canAsk,
    inProject,
    inState,
    lastWord,
    progress,
    projectCounts,
    stateCounts,
    waitingSessions,
    type StateFilter,
  } from "../lib/overview";
  import { markOf } from "../lib/tree";
  import type { Session } from "../lib/types";

  interface Props {
    sessions: Session[];
    now: number;
    pending: boolean;
    run: (path: string, body: Record<string, unknown>, what: string) => Promise<boolean>;
    ackOf: (session: Session) => number | null;
    onanswered: (sessionId: string) => void;
    onselect: (sessionId: string) => void;
  }

  let { sessions, now, pending, run, ackOf, onanswered, onselect }: Props = $props();

  let shown = $state<StateFilter>("active");
  let project = $state(ALL_PROJECTS);

  const states = $derived(stateCounts(sessions, project));
  const projects = $derived(projectCounts(sessions, shown));
  const showsAsks = $derived(shown === "active" || shown === "blocked" || shown === "all");
  const asking = $derived(
    showsAsks ? waitingSessions(sessions).filter((session) => inProject(session, project)) : [],
  );
  const tiles = $derived(
    byUrgency(sessions).filter(
      (session) => markOf(session) !== "blocked" && inState(session, shown) && inProject(session, project),
    ),
  );
</script>

{#snippet where(session: Session)}
  <span class="where">
    {session.workspace.project}{#if session.workspace.branch}<span class="branch"> · {session.workspace.branch}</span>{/if}
  </span>
{/snippet}

{#snippet refs(session: Session)}
  {@const ws = session.workspace}
  {#if ws.issue || ws.pr}
    <span class="refs">
      {#if ws.issue}
        {#if ws.issue_url}
          <a href={ws.issue_url} target="_blank" rel="noreferrer" title="Open issue {ws.issue}">{ws.issue}</a>
        {:else}
          <span>{ws.issue}</span>
        {/if}
      {/if}
      {#if ws.pr}
        {#if ws.pr_url}
          <a href={ws.pr_url} target="_blank" rel="noreferrer" title="Open pull request #{ws.pr}">PR #{ws.pr}</a>
        {:else}
          <span>PR #{ws.pr}</span>
        {/if}
      {/if}
    </span>
  {/if}
{/snippet}

{#snippet tile(session: Session)}
  {@const mark = markOf(session)}
  {@const tasks = progress(session)}
  {@const said = lastWord(session)}
  <li class={["tile", mark]}>
    <button type="button" class="open-tile" onclick={() => onselect(session.session_id)}>
      <span class="tile-head">
        <StatusMark {mark} />
        <span class="name">{displayName(session)}</span>
        {#if session.recap?.last_said_at}
          <span class="when">{ago(session.recap.last_said_at, now)}</span>
        {/if}
      </span>
      {@render where(session)}
      {#if tasks}
        <span class="progress">
          <span class="bar" aria-hidden="true">
            <span class="fill" style="width: {Math.min(100, (100 * tasks.done) / tasks.total)}%"></span>
          </span>
          <span class="tally">{tasks.done}/{tasks.total} tasks</span>
          {#if tasks.current}<span class="current">{tasks.current}</span>{/if}
        </span>
      {/if}
      {#if said}<span class="said">{said}</span>{/if}
    </button>
    {#if session.workspace.issue || session.workspace.pr || canAsk(session)}
      <div class="tile-foot">
        {@render refs(session)}
        {#if canAsk(session)}
          <button
            type="button"
            class="ask"
            title="Send /dev10x:ask so {displayName(session)} asks its open questions here"
            disabled={pending}
            onclick={() =>
              run("/command", { session_id: session.session_id, command: "ask" }, `Sent /dev10x:ask to ${displayName(session)}`)}
            >Ask</button
          >
        {/if}
      </div>
    {/if}
  </li>
{/snippet}

<section class="overview" aria-label="Overview of every session">
  <div class="filters">
    <div class="chips" role="radiogroup" aria-label="Filter by state">
      {#each STATE_FILTERS as [value, label] (value)}
        <button
          type="button"
          role="radio"
          aria-checked={shown === value}
          class={["chip", value, { on: shown === value }]}
          onclick={() => (shown = value)}
        >
          {label} <span class="count">{states[value]}</span>
        </button>
      {/each}
    </div>
    <div class="chips" role="radiogroup" aria-label="Filter by project">
      <button
        type="button"
        role="radio"
        aria-checked={project === ALL_PROJECTS}
        class={["chip", { on: project === ALL_PROJECTS }]}
        onclick={() => (project = ALL_PROJECTS)}
      >
        All projects
      </button>
      {#each projects as [name, count] (name)}
        <button
          type="button"
          role="radio"
          aria-checked={project === name}
          class={["chip", { on: project === name }]}
          onclick={() => (project = name)}
        >
          {name} <span class="count">{count}</span>
        </button>
      {/each}
    </div>
  </div>

  {#if asking.length}
    <section class="block" aria-label="Waiting on you">
      <h2>Waiting on you <span class="count">{asking.length}</span></h2>
      <ol class="asks">
        {#each asking as session (session.session_id)}
          {@const tasks = progress(session)}
          <li class="ask">
            <div class="ask-head">
              <StatusMark mark="blocked" />
              <span class="name">{displayName(session)}</span>
              {@render where(session)}
              {#if tasks}<span class="tally">{tasks.done}/{tasks.total} tasks</span>{/if}
              {@render refs(session)}
              <button type="button" class="open" onclick={() => onselect(session.session_id)}>Open session</button>
            </div>
            <AnswerDock
              {session}
              {pending}
              {run}
              afterAnswer="stay"
              onafteranswer={() => {}}
              onanswered={() => onanswered(session.session_id)}
              otherQuestions={0}
              ackSince={ackOf(session)}
              showAfter={false}
            />
          </li>
        {/each}
      </ol>
    </section>
  {/if}

  {#if tiles.length}
    <ul class="tiles" aria-label="Sessions">
      {#each tiles as session (session.session_id)}
        {@render tile(session)}
      {/each}
    </ul>
  {:else if !asking.length}
    <p class="quiet">
      {sessions.length ? "No session matches these filters." : "No sessions are running. Each one appears here the moment it starts."}
    </p>
  {/if}
</section>

<style>
  .overview {
    height: 100%;
    overflow-y: auto;
    padding: var(--space-4) var(--space-6) var(--space-8);
    scrollbar-width: thin;
  }

  ol,
  ul {
    margin: 0;
    padding: 0;
    list-style: none;
  }

  button {
    font: inherit;
    color: inherit;
    text-align: left;
    cursor: pointer;
  }

  .count,
  .tally,
  .when {
    font-variant-numeric: tabular-nums;
  }

  .count {
    color: var(--ink-faint);
  }

  .quiet {
    margin: 0;
    color: var(--ink-soft);
    font-size: var(--step--1);
  }

  .filters {
    display: grid;
    gap: var(--space-2);
    margin-bottom: var(--space-4);
  }

  .chips {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-1);
  }

  .chip {
    padding: 0.15rem 0.6rem;
    background: transparent;
    border: 1px solid var(--rule-strong);
    border-radius: 999px;
    color: var(--ink-soft);
    font-size: var(--step--1);
    font-weight: 600;
    transition:
      background 140ms var(--ease-out),
      border-color 140ms var(--ease-out);
  }

  .chip:hover {
    border-color: var(--ink);
    color: var(--ink);
  }

  .chip.on {
    background: var(--ink);
    border-color: var(--ink);
    color: var(--paper);
  }

  .chip.on .count {
    color: inherit;
    opacity: 0.7;
  }

  .chip.blocked:not(.on) {
    border-color: var(--amber);
    color: var(--amber-ink);
  }

  h2 {
    display: inline-flex;
    align-items: baseline;
    gap: var(--space-2);
    margin: 0 0 var(--space-2);
    font-family: var(--font-display);
    font-size: 0.78rem;
    font-weight: 650;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--ink-soft);
  }

  .block {
    margin-bottom: var(--space-6);
  }

  .asks {
    display: grid;
    gap: var(--space-3);
  }

  .ask {
    border: 1px solid var(--amber);
    border-radius: 4px;
    overflow: hidden;
  }

  .ask-head {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-1) var(--space-3);
    padding: var(--space-2) var(--space-4);
    background: var(--paper);
    border-bottom: 1px solid var(--amber);
  }

  .open {
    margin-left: auto;
    padding: 0;
    background: none;
    border: none;
    color: var(--ink);
    font-size: var(--step--1);
    font-weight: 600;
    text-decoration: underline;
    text-decoration-color: var(--amber);
    text-underline-offset: 3px;
  }

  .name {
    min-width: 0;
    font-family: var(--font-display);
    font-weight: 650;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .where {
    min-width: 0;
    color: var(--ink-soft);
    font-size: 0.74rem;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .branch {
    color: var(--ink-faint);
  }

  .tally {
    color: var(--ink-soft);
    font-size: 0.74rem;
  }

  .when {
    color: var(--ink-faint);
    font-size: 0.72rem;
  }

  .tiles {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(16rem, 1fr));
    gap: var(--space-3);
  }

  .tile {
    display: flex;
    flex-direction: column;
    background: var(--paper);
    border: 1px solid var(--rule);
    border-left: 3px solid var(--rule-strong);
    border-radius: 4px;
    transition: background 140ms var(--ease-out);
  }

  .tile:hover,
  .tile:focus-within {
    background: var(--paper-sunk);
  }

  .tile.working {
    border-left-color: var(--working);
  }

  .open-tile {
    flex: 1;
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    width: 100%;
    padding: var(--space-3) var(--space-4) var(--space-2);
    background: none;
    border: none;
  }

  .open-tile:focus-visible {
    outline: 2px solid var(--focus);
    outline-offset: -2px;
  }

  .tile-head {
    display: flex;
    align-items: center;
    gap: var(--space-2);
  }

  .tile-head .name {
    flex: 1;
  }

  .progress {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
    gap: 0.2rem var(--space-2);
    font-size: 0.74rem;
  }

  .bar {
    height: 0.3rem;
    border-radius: 2px;
    background: var(--rule);
    overflow: hidden;
  }

  .fill {
    display: block;
    height: 100%;
    background: var(--working);
  }

  .current {
    grid-column: 1 / -1;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .said {
    color: var(--ink-soft);
    font-size: var(--step--1);
    overflow: hidden;
    display: -webkit-box;
    -webkit-line-clamp: 3;
    line-clamp: 3;
    -webkit-box-orient: vertical;
    overflow-wrap: anywhere;
  }

  .refs {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-1);
    font-size: 0.7rem;
    font-weight: 600;
  }

  .tile-foot {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: 0 var(--space-4) var(--space-3);
  }

  .ask {
    margin-left: auto;
    padding: 0.1rem 0.6rem;
    background: transparent;
    border: 1px solid var(--rule-strong);
    border-radius: 3px;
    font-size: 0.72rem;
    font-weight: 650;
  }

  .ask:hover:not(:disabled) {
    border-color: var(--ink);
  }

  .ask:disabled {
    opacity: 0.5;
    cursor: progress;
  }

  .ask:focus-visible {
    outline: 2px solid var(--focus);
    outline-offset: 2px;
  }

  .refs > * {
    padding: 0 0.35rem;
    border: 1px solid var(--rule);
    border-radius: 2px;
    color: var(--ink-soft);
  }

  .refs a {
    color: var(--ink);
    text-decoration: none;
  }

  .refs a:hover,
  .refs a:focus-visible {
    border-color: var(--ink);
    text-decoration: underline;
  }

  @media (max-width: 48rem) {
    .overview {
      padding: var(--space-3) var(--space-4) var(--space-6);
    }

    .open {
      margin-left: 0;
    }
  }
</style>
