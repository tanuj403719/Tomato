import { useQuery } from "@tanstack/react-query";
import { createContext, use, useSyncExternalStore } from "react";
import { isRunningInAnotherTab } from "@/features/scenarios/runLock";
import type { RunState } from "@/features/scenarios/scenario";
import type { ScenarioRunner } from "@/features/scenarios/ScenarioRunner";
import { ACTOR_KEY } from "@/features/session/actor";

/** How often this tab looks whether another one is playing a scenario. */
const LOCK_POLL_MS = 2_000;

/** Holds the runner of the current demo session, or null if there is no session. */
export const ScenarioContext = createContext<ScenarioRunner | null>(null);

/** Returns the runner. Only for components that need a running demo session. */
export function useScenarioRunner(): ScenarioRunner {
  const runner = use(ScenarioContext);
  if (!runner) throw new Error("useScenarioRunner needs a running demo session");
  return runner;
}

/** Does nothing. For components that have no runner to listen to. */
const noSubscription = () => () => {};
/** There is no run without a runner. */
const noRun = () => null;

/**
 * Returns the current or latest run, and draws the component again after every change. Null if
 * nothing was started yet, or without a demo session.
 */
export function useCurrentRun(): RunState | null {
  const runner = use(ScenarioContext);
  return useSyncExternalStore(
    runner?.subscribe ?? noSubscription,
    runner?.getState ?? noRun,
  );
}

/**
 * Finds out whether another tab of this browser is playing a scenario of the same demo.
 *
 * It only asks the browser, so it costs no request. Asking again and again is more reliable than a
 * message from the other tab: a tab that crashes sends no message.
 */
export function useRunInAnotherTab(sessionId: string) {
  const { data = false, refetch } = useQuery({
    queryKey: [ACTOR_KEY, sessionId, "scenario-lock"],
    queryFn: () => isRunningInAnotherTab(sessionId),
    refetchInterval: LOCK_POLL_MS,
    staleTime: 0,
  });
  return { isElsewhere: data, checkAgain: () => void refetch() };
}
