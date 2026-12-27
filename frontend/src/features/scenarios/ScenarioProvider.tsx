import { use, useEffect, useState, useSyncExternalStore, type ReactNode } from "react";
import type { Fleet } from "@/features/rider/simulation/Fleet";
import { FleetContext } from "@/features/rider/simulation/FleetContext";
import { ScenarioContext } from "@/features/scenarios/ScenarioContext";
import { ScenarioRunner } from "@/features/scenarios/ScenarioRunner";
import { useDemoSession } from "@/features/session/DemoSessionContext";

const SESSION_OVER = "The demo session has ended.";

/** Does nothing, see below. */
const noSubscription = () => () => {};

/**
 * Keeps the scenario runner of the running demo session.
 *
 * It is above the router, like the simulated riders. So the visitor can look at the fleet map while
 * a scenario goes on. When the session ends or is replaced, the run ends with it.
 */
export function ScenarioProvider({ children }: { children: ReactNode }) {
  const { demo } = useDemoSession();
  const fleet = use(FleetContext);

  // There is exactly one fleet per session, so another fleet also means another runner. See
  // DemoSessionProvider for this way of comparing with the last time.
  const [current, setCurrent] = useState<{
    fleet: Fleet;
    runner: ScenarioRunner;
  } | null>(null);
  if (fleet !== (current?.fleet ?? null)) {
    setCurrent(
      fleet && demo.status === "active"
        ? { fleet, runner: new ScenarioRunner({ ...demo, fleet }) }
        : null,
    );
  }

  const runner = current?.runner ?? null;
  useEffect(() => () => runner?.stop(SESSION_OVER), [runner]);

  // At this moment the backend refuses everything, even if we cannot reach it to ask.
  const endsAt = demo.status === "active" ? demo.endsAt : null;
  useEffect(() => {
    if (!runner || endsAt === null) return;
    const timer = setTimeout(
      () => runner.stop(SESSION_OVER),
      Math.max(0, endsAt - Date.now()),
    );
    return () => clearTimeout(timer);
  }, [runner, endsAt]);

  // Closing or reloading the tab ends a run, so the browser asks first.
  const isRunning = useSyncExternalStore(
    runner?.subscribe ?? noSubscription,
    () => runner?.getState()?.status === "RUNNING",
  );
  useEffect(() => {
    if (!isRunning) return;
    /** Makes the browser show its own question. We cannot choose the words. */
    const askFirst = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", askFirst);
    return () => window.removeEventListener("beforeunload", askFirst);
  }, [isRunning]);

  return <ScenarioContext value={runner}>{children}</ScenarioContext>;
}
