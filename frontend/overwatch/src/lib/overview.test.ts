import { describe, expect, it } from "vitest";

import {
  ALL_PROJECTS,
  byUrgency,
  canAsk,
  inProject,
  inState,
  isOverviewHash,
  lastWord,
  progress,
  projectCounts,
  projectOf,
  stateCounts,
  waitingSessions,
  waitsNow,
} from "./overview";
import { makeSession as session, makeWorkspace } from "./testing";
import type { Decision, SessionRecap } from "./types";

const decision = (id: string, created: string): Decision => ({
  decision_id: id,
  session_id: "s1",
  question: `Question ${id}?`,
  header: `Header ${id}`,
  options: ["A", "B"],
  multi_select: false,
  created,
});

const recap = (overrides: Partial<SessionRecap> = {}): SessionRecap => ({
  tasks_done: 0,
  tasks_total: 0,
  current_task: "",
  last_said: "",
  last_said_at: "",
  ...overrides,
});

const waiting = (id: string, decisions: Decision[] = []) =>
  session({ session_id: id, status: "waiting", group: "needs-you", decisions });

describe("isOverviewHash", () => {
  it.each([
    ["", true],
    ["#", true],
    ["#overview", true],
    ["#sid-1", false],
  ])("%s → %s", (hash, expected) => {
    expect(isOverviewHash(hash)).toBe(expected);
  });
});

describe("waitsNow", () => {
  it.each([
    ["a session that needs you", waiting("s1"), true],
    ["an idle session holding an old decision", session({ decisions: [decision("d1", "2026-11-26T08:00:00Z")] }), false],
    ["a working session", session({ status: "busy", group: "working" }), false],
  ])("%s → %s", (_, each, expected) => {
    expect(waitsNow(each)).toBe(expected);
  });
});

describe("canAsk", () => {
  it.each([
    ["an idle session in a pane", session({ status: "idle", pane_id: "w1:p1" }), true],
    ["an idle session outside Herdr", session({ status: "idle", pane_id: "" }), false],
    ["a busy session", session({ status: "busy", pane_id: "w1:p1" }), false],
  ])("%s → %s", (_, each, expected) => {
    expect(canAsk(each)).toBe(expected);
  });
});

describe("waitingSessions", () => {
  it("keeps only sessions that wait now, the longest-asked first", () => {
    const sessions = [
      waiting("screen"),
      waiting("late", [decision("d2", "2026-11-26T09:00:00Z")]),
      session({ session_id: "stale", decisions: [decision("d0", "2026-11-25T08:00:00Z")] }),
      waiting("early", [decision("d3", "2026-11-26T10:00:00Z"), decision("d1", "2026-11-26T08:00:00Z")]),
    ];
    expect(waitingSessions(sessions).map((each) => each.session_id)).toEqual(["early", "late", "screen"]);
  });

  it("is empty when nothing waits", () => {
    expect(waitingSessions([session({ status: "busy", group: "working" })])).toEqual([]);
  });
});

describe("filters", () => {
  const blocked = session({
    session_id: "b",
    status: "waiting",
    group: "needs-you",
    workspace: makeWorkspace({ project: "tt-pos" }),
  });
  const working = session({ session_id: "w", status: "busy", group: "working", workspace: makeWorkspace({ project: "KB" }) });
  const idle = session({ session_id: "i", status: "idle", group: "done", workspace: makeWorkspace({ project: "KB" }) });
  const done = session({ session_id: "d", status: "done", group: "done", workspace: makeWorkspace({ project: "tt-pos" }) });
  const all = [blocked, working, idle, done];

  it.each([
    ["active", ["b", "w"]],
    ["blocked", ["b"]],
    ["working", ["w"]],
    ["idle", ["i"]],
    ["done", ["d"]],
    ["all", ["b", "w", "i", "d"]],
  ] as const)("state %s keeps %j", (state, expected) => {
    expect(all.filter((each) => inState(each, state)).map((each) => each.session_id)).toEqual(expected);
  });

  it.each([
    [ALL_PROJECTS, ["b", "w", "i", "d"]],
    ["KB", ["w", "i"]],
  ])("project %j keeps %j", (project, expected) => {
    expect(all.filter((each) => inProject(each, project)).map((each) => each.session_id)).toEqual(expected);
  });

  it("counts each state within the chosen project", () => {
    expect(stateCounts(all, "tt-pos")).toEqual({ active: 1, blocked: 1, working: 0, idle: 0, done: 1, all: 2 });
  });

  it("counts each project within the chosen state, by name", () => {
    expect(projectCounts(all, "all")).toEqual([
      ["KB", 2],
      ["tt-pos", 2],
    ]);
  });

  it("names a session without a project by its folder", () => {
    expect(projectOf(session({ cwd: "/tmp/x", workspace: makeWorkspace({ project: "" }) }))).toBe("/tmp/x");
  });
});

describe("byUrgency", () => {
  it("puts blocked sessions first, then working, then by name", () => {
    const sessions = [
      session({ session_id: "idle", name: "a", group: "done", status: "idle" }),
      session({ session_id: "work-b", name: "b", group: "working", status: "busy" }),
      session({ session_id: "work-a", name: "a", group: "working", status: "busy" }),
      session({ session_id: "blocked", name: "z", group: "needs-you", status: "waiting" }),
    ];
    expect(byUrgency(sessions).map((each) => each.session_id)).toEqual(["blocked", "work-a", "work-b", "idle"]);
  });
});

describe("progress", () => {
  it("reports task progress and the current task", () => {
    const tracked = session({ recap: recap({ tasks_done: 2, tasks_total: 5, current_task: "Testing" }) });
    expect(progress(tracked)).toEqual({ done: 2, total: 5, current: "Testing" });
  });

  it.each([
    ["no recap", session()],
    ["no task list", session({ recap: recap() })],
  ])("is empty with %s", (_, each) => {
    expect(progress(each)).toBeNull();
  });
});

describe("lastWord", () => {
  it.each([
    ["the last thing said", session({ recap: recap({ last_said: "Tests pass." }), summary: "s" }), "Tests pass."],
    ["the bus summary", session({ summary: "Waiting on CI" }), "Waiting on CI"],
    ["the bus summary when nothing was said", session({ recap: recap(), summary: "Waiting on CI" }), "Waiting on CI"],
    ["the last screen line", session({ excerpt: "first\n  last line  \n\n" }), "last line"],
    ["nothing", session(), ""],
  ])("falls back to %s", (_, each, expected) => {
    expect(lastWord(each)).toBe(expected);
  });
});
