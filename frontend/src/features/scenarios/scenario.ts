import type { ApiCall } from "@/features/scenarios/recordCalls";
import type { PreconditionName } from "@/features/scenarios/preconditions";
import type { ScenarioRun } from "@/features/scenarios/ScenarioRun";

/*
 * What a demo scenario is, and what is known while it runs.
 *
 * A scenario is a list of steps. It is written down as data (`ScenarioDefinition`), and one program
 * (`ScenarioRunner`) can play all of them. That is called orchestration: like the conductor of an
 * orchestra, the runner makes no music of its own. It only says who plays when. The real work is
 * done by the same backend endpoints that the portals use.
 */

/**
 * State of a step. Together with the rules in `ScenarioRunner`, this is a state machine: a step is
 * always in exactly one state, and only a few changes are possible.
 *
 * - `PENDING`: its turn has not come yet.
 * - `RUNNING`: works right now.
 * - `SUCCEEDED`: every check was right.
 * - `FAILED`: a check was wrong, a request was refused, or the time was over.
 * - `CANCELLED`: the run ended before the step was finished, or before it began.
 */
export type StepStatus = "PENDING" | "RUNNING" | "SUCCEEDED" | "FAILED" | "CANCELLED";

/** State of a whole run. */
export type RunStatus = Exclude<StepStatus, "PENDING">;

/** One step of a scenario. */
export interface ScenarioStep {
  title: string;
  /** A step that takes longer has failed. In seconds. */
  limitSeconds: number;
  /**
   * Does the work, and checks with answers of the backend that it has worked. A step in which
   * nothing was checked says nothing.
   */
  work: (run: ScenarioRun) => Promise<void>;
}

/** Everything that is fixed about a scenario before it starts. */
export interface ScenarioDefinition {
  /** Short name for programs, for example "offer-timeout". */
  id: string;
  name: string;
  /** The idea from software engineering that can be seen. */
  concept: string;
  description: string;
  /** How long a run has taken in our tests, about. Only for the visitor's planning. In seconds. */
  expectedSeconds: number;
  /** A run that takes longer is stopped. In seconds. */
  maximumSeconds: number;
  /** What must be true at the start. The first step checks exactly these. */
  preconditions: PreconditionName[];
  /** What stays behind if somebody cancels. */
  afterCancelling: string;
  /** What was shown, in simple words. One entry is one paragraph. */
  lesson: string[];
  /** Shows the riders on a map while the scenario runs. */
  hasMap?: boolean;
  /**
   * Creates the steps. It is a function, so every run gets new ones: steps remember things in
   * variables, such as the order they have placed, and two runs must not share them.
   */
  createSteps: () => ScenarioStep[];
}

/** A statement and whether it was true. In tests, this is called an assertion. */
export interface Check {
  /** What should be true, for example "Exactly one offer was accepted". */
  label: string;
  hasPassed: boolean;
  /** What the backend has really answered, for example "1 accepted, 2 closed". */
  evidence: string;
}

/** What a run is waiting for at the moment. */
export interface Waiting {
  label: string;
  /** End of the time by the clock of the server, or null if there is none. In milliseconds. */
  endsAt: number | null;
  /** What the latest answer said. */
  latest: string | null;
}

/** What is known about a step during and after a run. */
export interface StepState {
  title: string;
  status: StepStatus;
  /** Null if it never began. In milliseconds, like all times here. */
  startedAt: number | null;
  finishedAt: number | null;
  checks: Check[];
  calls: ApiCall[];
  /** Why it failed, or null. */
  problem: string | null;
}

/** A value that the scenario is about, for example an idempotency key. */
export interface RunFact {
  name: string;
  value: string;
}

/** An order that a run has placed. */
export interface RunOrder {
  id: string;
  /** Which of the three customers has placed it. Only this one can open its page. */
  customerNumber: number;
}

/** Everything the page can show about a run. A new object is made for every change. */
export interface RunState {
  scenario: ScenarioDefinition;
  status: RunStatus;
  startedAt: number;
  finishedAt: number | null;
  steps: StepState[];
  waiting: Waiting | null;
  facts: RunFact[];
  /** Orders that this run has placed, oldest first. */
  orders: RunOrder[];
  /** Why the run ended early, or null. */
  problem: string | null;
  /** Whether the visitor has seen the result. Until then, other pages mention it. */
  wasSeen: boolean;
}

/** Returns the number of the step that is running, or of the last one that ran. Starts with 0. */
export function currentStep({ steps }: RunState): number {
  return Math.max(
    0,
    steps.findLastIndex(({ startedAt }) => startedAt !== null),
  );
}

/**
 * Whether a run ended because it was not allowed to begin. The first step of every scenario only
 * looks at the preconditions, so nothing was changed.
 */
export function wasBlocked({ steps }: RunState): boolean {
  return steps[0]?.status === "FAILED";
}
