/*
 * A scenario lives in the memory of a browser tab, so a reload ends it without a word. The orders
 * it has placed are still in the database. To be able to say that, the runner leaves a note.
 *
 * sessionStorage belongs to one tab and survives a reload. The note contains IDs and never a token.
 */

const NAME = "tomato-live:scenario-run";

/** What is known about a run that a reload has interrupted. */
export interface RunNote {
  sessionId: string;
  scenarioId: string;
  /** Title of the step that was running. */
  step: string;
  orderIds: string[];
}

/** Whether a stored value has the right form. Anybody can change it in their own browser. */
function isRunNote(value: unknown): value is RunNote {
  if (typeof value !== "object" || value === null) return false;
  const { sessionId, scenarioId, step, orderIds } = value as Partial<RunNote>;
  return (
    [sessionId, scenarioId, step].every((text) => typeof text === "string") &&
    Array.isArray(orderIds) &&
    orderIds.every((id) => typeof id === "string")
  );
}

/** Writes down how far a run has come. */
export function saveRunNote(note: RunNote) {
  try {
    sessionStorage.setItem(NAME, JSON.stringify(note));
  } catch {
    // Without storage, a reload is simply not explained.
  }
}

/** Deletes the note. */
export function forgetRunNote() {
  try {
    sessionStorage.removeItem(NAME);
  } catch {
    // Nothing can be stored, so nothing has to be deleted.
  }
}

/**
 * Reads the note of an interrupted run.
 *
 * @param sessionId - The current demo session. A note about another one is useless.
 */
export function readRunNote(sessionId: string): RunNote | null {
  try {
    const text = sessionStorage.getItem(NAME);
    const value: unknown = text ? JSON.parse(text) : null;
    return isRunNote(value) && value.sessionId === sessionId ? value : null;
  } catch {
    // The browser forbids storage, or the text is damaged.
    return null;
  }
}
