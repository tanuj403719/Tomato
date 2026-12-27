import { getOverview, getWorkers } from "@/api/operations";
import { WORKER_STATE, WORKERS } from "@/features/operations/operationsTexts";
import type { ScenarioDefinition, ScenarioStep } from "@/features/scenarios/scenario";
import type { ScenarioRun } from "@/features/scenarios/ScenarioRun";
import { formatDuration } from "@/lib/format";

/** What a scenario can demand before it starts. */
export type PreconditionName = "time" | "workers" | "free-riders";

/** A demand in words, and the question to the backend that decides it. */
interface Precondition {
  describe: (scenario: ScenarioDefinition) => string;
  check: (run: ScenarioRun, label: string) => Promise<void> | void;
}

/**
 * All demands in one place. The cards show the same words that the first step checks, so the page
 * can never promise something that nobody looks at.
 */
const PRECONDITIONS: Record<PreconditionName, Precondition> = {
  // Otherwise the backend would refuse the rider in the middle of the ride.
  time: {
    describe: ({ maximumSeconds }) =>
      `Your demo lasts at least ${Math.ceil(maximumSeconds / 60)} more minutes`,
    check: (run, label) => {
      const left = run.endsAt - Date.now();
      const isEnough = left >= run.scenario.maximumSeconds * 1000;
      run.check(label, isEnough, `${formatDuration(left)} left.`);
    },
  },
  // Without them, orders are stored but nobody looks for a rider.
  workers: {
    describe: () => "Both background workers are running",
    check: async (run, label) => {
      const { workers } = await getWorkers(run.sessionId, run.signal);
      run.check(
        label,
        workers.every(({ state }) => state === "RUNNING" || state === "DEGRADED"),
        workers
          .map(
            ({ type, state }) => `${WORKERS[type].name}: ${WORKER_STATE[state].label}.`,
          )
          .join(" "),
      );
    },
  },
  // An older order could take the place that a scenario needs, or ask a rider at the wrong moment.
  "free-riders": {
    describe: () => "No other order is waiting for a rider or on its way",
    check: async (run, label) => {
      const { orders } = await getOverview(run.sessionId, run.signal);
      run.check(
        label,
        orders.awaiting_assignment + orders.assigned === 0,
        `${orders.awaiting_assignment} waiting for a rider, ${orders.assigned} with a rider.`,
      );
    },
  },
};

/** Lists the demands of a scenario in words. */
export function describePreconditions(scenario: ScenarioDefinition): string[] {
  return scenario.preconditions.map((name) => PRECONDITIONS[name].describe(scenario));
}

/** First step of every scenario. It only reads, so a scenario that may not start changes nothing. */
export function checkPreconditions(): ScenarioStep {
  return {
    title: "Check the preconditions",
    limitSeconds: 15,
    work: async (run) => {
      for (const name of run.scenario.preconditions) {
        const { describe, check } = PRECONDITIONS[name];
        await check(run, describe(run.scenario));
      }
      await run.openArea();
    },
  };
}
