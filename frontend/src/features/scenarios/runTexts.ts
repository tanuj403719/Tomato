import type { StatusText } from "@/features/orders/orderStatus";
import { wasBlocked, type RunState, type StepState } from "@/features/scenarios/scenario";

/** Says how a step is going. */
export function describeStep({ status, startedAt }: StepState): StatusText {
  switch (status) {
    case "PENDING":
      return { tone: "planned", label: "Not started" };
    case "RUNNING":
      return { tone: "loading", label: "Running" };
    case "SUCCEEDED":
      return { tone: "ok", label: "Passed" };
    case "FAILED":
      return { tone: "down", label: "Failed" };
    case "CANCELLED":
      return { tone: "unknown", label: startedAt === null ? "Not run" : "Cancelled" };
  }
}

/** Says how a run is going or has ended. */
export function describeRun(run: RunState): StatusText {
  switch (run.status) {
    case "RUNNING":
      return { tone: "loading", label: "Running" };
    case "SUCCEEDED":
      return { tone: "ok", label: "Passed" };
    case "CANCELLED":
      return { tone: "unknown", label: "Cancelled" };
    case "FAILED":
      return wasBlocked(run)
        ? { tone: "warning", label: "Could not start" }
        : { tone: "down", label: "Failed" };
  }
}

/** Counts the checks of a run, and those that were right. */
export function countChecks({ steps }: RunState): { passed: number; total: number } {
  const checks = steps.flatMap((step) => step.checks);
  return {
    passed: checks.filter(({ hasPassed }) => hasPassed).length,
    total: checks.length,
  };
}
