import { displayName } from "./format";
import { markOf, type Mark } from "./tree";
import type { Session } from "./types";

export const OVERVIEW_HASH = "#overview";

const RANK: Record<Mark, number> = { blocked: 0, working: 1, done: 2, idle: 3 };

export interface Progress {
  done: number;
  total: number;
  current: string;
}

export type StateFilter = "active" | Mark | "all";

export const STATE_FILTERS: [StateFilter, string][] = [
  ["active", "Active"],
  ["blocked", "Needs you"],
  ["working", "Working"],
  ["idle", "Idle"],
  ["done", "Done"],
  ["all", "All"],
];

export const ALL_PROJECTS = "";

export function projectOf(session: Session): string {
  return session.workspace.project || session.cwd;
}

export function inState(session: Session, state: StateFilter): boolean {
  const mark = markOf(session);
  if (state === "all") return true;
  if (state === "active") return mark === "blocked" || mark === "working";
  return mark === state;
}

export function inProject(session: Session, project: string): boolean {
  return project === ALL_PROJECTS || projectOf(session) === project;
}

export function stateCounts(sessions: Session[], project: string): Record<StateFilter, number> {
  const scoped = sessions.filter((session) => inProject(session, project));
  return Object.fromEntries(
    STATE_FILTERS.map(([state]) => [state, scoped.filter((session) => inState(session, state)).length]),
  ) as Record<StateFilter, number>;
}

export function projectCounts(sessions: Session[], state: StateFilter): [string, number][] {
  const counts = new Map<string, number>();
  for (const session of sessions.filter((each) => inState(each, state))) {
    counts.set(projectOf(session), (counts.get(projectOf(session)) ?? 0) + 1);
  }
  return [...counts].sort(([a], [b]) => a.localeCompare(b));
}

export function isOverviewHash(hash: string): boolean {
  return hash === "" || hash === "#" || hash === OVERVIEW_HASH;
}

export function canAsk(session: Session): boolean {
  return session.status === "idle" && Boolean(session.pane_id);
}

export function waitsNow(session: Session): boolean {
  return session.group === "needs-you";
}

function askedAt(session: Session): string {
  return session.decisions.map((decision) => decision.created).sort()[0] ?? "";
}

export function waitingSessions(sessions: Session[]): Session[] {
  const waiting = sessions.filter(waitsNow);
  const dated = waiting.filter((session) => askedAt(session)).sort((a, b) => askedAt(a).localeCompare(askedAt(b)));
  return [...dated, ...waiting.filter((session) => !askedAt(session))];
}

export function byUrgency(sessions: Session[]): Session[] {
  return [...sessions].sort(
    (a, b) => RANK[markOf(a)] - RANK[markOf(b)] || displayName(a).localeCompare(displayName(b)),
  );
}

export function progress(session: Session): Progress | null {
  const recap = session.recap;
  if (!recap?.tasks_total) return null;
  return { done: recap.tasks_done, total: recap.tasks_total, current: recap.current_task };
}

export function lastWord(session: Session): string {
  const said = session.recap?.last_said || session.summary;
  if (said) return said;
  const lines = session.excerpt.split("\n").map((line) => line.trim()).filter(Boolean);
  return lines.at(-1) ?? "";
}
