import { displayName } from "./format";
import { asksQuestion, questionKey } from "./selection";
import type { Session } from "./types";

export type Asked = Record<string, string>;

export interface Alert {
  sessionId: string;
  title: string;
  body: string;
  tag: string;
}

export function askedNow(sessions: Session[]): Asked {
  return Object.fromEntries(
    sessions.filter(asksQuestion).map((session) => [session.session_id, questionKey(session)]),
  );
}

function questionText(session: Session): string {
  const decision = session.decisions[0];
  if (decision) {
    const more = session.decisions.length - 1;
    return more ? `${decision.question} (+${more} more)` : decision.question;
  }
  return session.prompt?.question ?? "Waiting for your answer.";
}

export function freshAlerts(sessions: Session[], before: Asked | null): Alert[] {
  if (before === null) return [];
  return sessions
    .filter((session) => asksQuestion(session) && before[session.session_id] !== questionKey(session))
    .map((session) => ({
      sessionId: session.session_id,
      title: `${displayName(session)} asks`,
      body: questionText(session),
      tag: `overwatch-${session.session_id}`,
    }));
}
