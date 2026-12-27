import { ApiError } from "@/api/errors";
import { withRunLock } from "@/features/scenarios/runLock";
import { forgetRunNote, saveRunNote } from "@/features/scenarios/runNote";
import {
  currentStep,
  type RunState,
  type RunStatus,
  type ScenarioDefinition,
  type ScenarioStep,
  type StepState,
} from "@/features/scenarios/scenario";
import {
  ScenarioError,
  ScenarioRun,
  type ScenarioWorld,
} from "@/features/scenarios/ScenarioRun";

/** Why a run ends before its last step. Used as the reason of an `AbortSignal`. */
class RunEnded extends Error {
  readonly status: Extract<RunStatus, "FAILED" | "CANCELLED">;

  constructor(status: "FAILED" | "CANCELLED", message: string) {
    super(message);
    this.status = status;
  }
}

/** Translates anything that a step has thrown into a state and a sentence. */
function explain(error: unknown): { status: RunStatus; problem: string } {
  if (error instanceof RunEnded) return { status: error.status, problem: error.message };
  if (error instanceof ScenarioError) return { status: "FAILED", problem: error.message };
  if (error instanceof ApiError) {
    const start = error.status === null ? "A request failed." : "The backend refused.";
    return { status: "FAILED", problem: `${start} ${error.message}` };
  }
  // A mistake in our own code. The console helps to find it, and the visitor gets the truth.
  console.error(error);
  return { status: "FAILED", problem: "The scenario itself has a mistake." };
}

/**
 * Plays scenarios, one after the other and never two at once.
 *
 * It works like somebody who follows a checklist: do a step, check it, tick it off, take the next
 * one. If something goes wrong, they stop and do not touch the rest.
 *
 * Almost everything here is asynchronous: `await` waits for an answer without blocking the page.
 * While a step waits, the visitor can click, scroll or open another page.
 *
 * A run can end at any moment: a wrong check, a time limit, the cancel button, the end of the demo
 * session. All of these use the same way, an `AbortController`. Think of an emergency stop that
 * every machine in a hall is connected to: whoever presses it, all of them stop.
 *
 * It is an ordinary class and not a component, so opening another page does not end a run.
 */
export class ScenarioRunner {
  private readonly world: ScenarioWorld;
  private readonly listeners = new Set<() => void>();
  private run: RunState | null = null;
  /** The emergency stop of the current run, or null if nothing is running. */
  private stopper: AbortController | null = null;

  constructor(world: ScenarioWorld) {
    this.world = world;
  }

  /** Returns the current or latest run. Same object until something changes, as React expects. */
  readonly getState = (): RunState | null => this.run;

  /**
   * Calls a function after every change.
   *
   * @returns A function that ends this.
   */
  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  /**
   * Plays a scenario from the first to the last step.
   *
   * @returns False if nothing was started, because one is already running in this tab or another
   *   one. Otherwise true, as soon as the run is over. How it went is in the state.
   */
  readonly start = async (scenario: ScenarioDefinition): Promise<boolean> => {
    // Set before the first `await`. So a second click a millisecond later already finds it.
    if (this.stopper) return false;
    const stopper = new AbortController();
    this.stopper = stopper;
    try {
      return await withRunLock(this.world.sessionId, () =>
        this.play(scenario, stopper.signal),
      );
    } finally {
      // Whatever a step has left behind can no longer send a request or change the page.
      stopper.abort(new RunEnded("CANCELLED", "The run is over."));
      this.stopper = null;
    }
  };

  /** Ends the run on request of the visitor. What the backend has already done stays done. */
  readonly cancel = () => {
    this.stopper?.abort(new RunEnded("CANCELLED", "You cancelled this run."));
  };

  /** Ends the run because something outside of it is over, such as the demo session. */
  stop(reason: string) {
    this.stopper?.abort(new RunEnded("CANCELLED", reason));
  }

  /** Remembers that the visitor has seen the result, so other pages no longer mention it. */
  readonly markSeen = () => {
    if (this.run && this.run.status !== "RUNNING" && !this.run.wasSeen) {
      this.change({ ...this.run, wasSeen: true });
    }
  };

  /** Plays all steps. Never fails: whatever happens becomes part of the state. */
  private async play(scenario: ScenarioDefinition, signal: AbortSignal): Promise<void> {
    const steps = scenario.createSteps();
    this.change({
      scenario,
      status: "RUNNING",
      startedAt: Date.now(),
      finishedAt: null,
      steps: steps.map(({ title }) => ({
        title,
        status: "PENDING",
        startedAt: null,
        finishedAt: null,
        checks: [],
        calls: [],
        problem: null,
      })),
      waiting: null,
      facts: [],
      orders: [],
      problem: null,
      wasSeen: false,
    });
    const run = new ScenarioRun(scenario, this.world, signal, (change) => {
      // An answer that arrives after the end belongs to nobody any more.
      if (!signal.aborted) this.change(change(this.run!));
    });
    // Rejects at the moment of the emergency stop. So the run ends even if a step does not notice.
    const stopped = new Promise<never>((_, reject) => {
      signal.addEventListener("abort", () => reject(signal.reason as Error), {
        once: true,
      });
    });
    // Without this line, the browser would report the end of a normal run as an unhandled error.
    stopped.catch(() => {});
    const timer = this.limit(scenario.maximumSeconds, "The whole scenario");
    try {
      for (const [index, step] of steps.entries()) {
        signal.throwIfAborted();
        await this.perform(index, step, run, stopped);
      }
      this.finish("SUCCEEDED", null);
    } catch (error) {
      const { status, problem } = explain(error);
      this.finish(status, problem);
    } finally {
      clearTimeout(timer);
      run.release();
    }
  }

  /** Does one step within its time limit. */
  private async perform(
    index: number,
    step: ScenarioStep,
    run: ScenarioRun,
    stopped: Promise<never>,
  ) {
    this.changeStep(index, { status: "RUNNING", startedAt: Date.now() });
    const timer = this.limit(step.limitSeconds, "This step");
    try {
      // The first of the two decides: the work is done, or the run was stopped.
      await Promise.race([step.work(run), stopped]);
    } finally {
      clearTimeout(timer);
    }
    if (!this.run!.steps[index]!.checks.length) {
      throw new ScenarioError("This step has checked nothing, so it proves nothing.");
    }
    this.changeStep(index, { status: "SUCCEEDED", finishedAt: Date.now() });
  }

  /** Presses the emergency stop when a time is over. Returns the timer. */
  private limit(seconds: number, what: string) {
    return setTimeout(() => {
      const latest = this.run?.waiting?.latest;
      const message = `${what} was not finished within ${seconds} seconds.`;
      this.stopper?.abort(
        new RunEnded("FAILED", latest ? `${message} Last answer: ${latest}` : message),
      );
    }, seconds * 1000);
  }

  /** Writes down the end. Steps that were not finished get the state that fits. */
  private finish(status: RunStatus, problem: string | null) {
    const run = this.run!;
    const now = Date.now();
    this.change({
      ...run,
      status,
      problem,
      finishedAt: now,
      waiting: null,
      steps: run.steps.map((step): StepState => {
        if (step.status === "RUNNING") {
          return { ...step, status, problem, finishedAt: now };
        }
        return step.status === "PENDING" ? { ...step, status: "CANCELLED" } : step;
      }),
    });
  }

  /** Changes one step. */
  private changeStep(index: number, changes: Partial<StepState>) {
    const run = this.run!;
    const steps = run.steps.with(index, { ...run.steps[index]!, ...changes });
    this.change({ ...run, steps });
  }

  /** Changes the state, updates the note for a reload, and tells everybody who listens. */
  private change(run: RunState) {
    this.run = run;
    if (run.status === "RUNNING") {
      saveRunNote({
        sessionId: this.world.sessionId,
        scenarioId: run.scenario.id,
        step: run.steps[currentStep(run)]?.title ?? "",
        orderIds: run.orders.map(({ id }) => id),
      });
    } else {
      forgetRunNote();
    }
    this.listeners.forEach((listener) => listener());
  }
}
