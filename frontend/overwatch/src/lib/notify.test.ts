import { describe, expect, it } from "vitest";

import { askedNow, freshAlerts } from "./notify";
import { makeSession as session } from "./testing";
import type { Decision } from "./types";

const decision = (id: string, question = `Question ${id}?`): Decision => ({
  decision_id: id,
  session_id: "s1",
  question,
  header: "H",
  options: ["A", "B"],
  multi_select: false,
  created: "2026-12-03T08:00:00Z",
});

const asking = (id: string, decisions: Decision[]) =>
  session({ session_id: id, name: id, status: "waiting", group: "needs-you", decisions });

describe("askedNow", () => {
  it("keys every session that asks by its question", () => {
    const sessions = [asking("s1", [decision("d1")]), session({ session_id: "s2", status: "busy" })];
    expect(askedNow(sessions)).toEqual({ s1: "d1" });
  });
});

describe("freshAlerts", () => {
  const sessions = [asking("s1", [decision("d1", "Ship it?")])];

  it("stays quiet on the first snapshot", () => {
    expect(freshAlerts(sessions, null)).toEqual([]);
  });

  it("stays quiet for a question already seen", () => {
    expect(freshAlerts(sessions, { s1: "d1" })).toEqual([]);
  });

  it("alerts on a new question", () => {
    expect(freshAlerts(sessions, {})).toEqual([
      { sessionId: "s1", title: "s1 asks", body: "Ship it?", tag: "overwatch-s1" },
    ]);
  });

  it("alerts when a session asks something else", () => {
    expect(freshAlerts(sessions, { s1: "d0" }).map((alert) => alert.sessionId)).toEqual(["s1"]);
  });

  it("counts the questions behind the first", () => {
    const many = [asking("s1", [decision("d1", "Ship it?"), decision("d2")])];
    expect(freshAlerts(many, {})[0].body).toBe("Ship it? (+1 more)");
  });
});
