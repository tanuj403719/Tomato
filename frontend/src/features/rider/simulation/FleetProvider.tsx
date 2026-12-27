import { useEffect, useState, type ReactNode } from "react";
import { config } from "@/config";
import { Fleet } from "@/features/rider/simulation/Fleet";
import { FleetContext } from "@/features/rider/simulation/FleetContext";
import { useDemoSession } from "@/features/session/DemoSessionContext";

/**
 * Keeps the simulated riders of the running demo session.
 *
 * It is above the router, so opening another page of the website does not stop anybody. Closing or
 * reloading the browser tab does: the simulation runs in this tab and nowhere else.
 *
 * All simulations end when the session ends, is replaced, or reaches its time limit.
 */
export function FleetProvider({ children }: { children: ReactNode }) {
  const { demo } = useDemoSession();
  const sessionId = demo.status === "active" ? demo.sessionId : null;
  const endsAt = demo.status === "active" ? demo.endsAt : null;

  // One fleet per session. See DemoSessionProvider for this way of comparing with the last time.
  const [current, setCurrent] = useState<{ sessionId: string; fleet: Fleet } | null>(
    null,
  );
  if (sessionId !== (current?.sessionId ?? null)) {
    setCurrent(
      sessionId === null
        ? null
        : {
            sessionId,
            fleet: new Fleet({
              intervalMs: config.riderLocationIntervalMs,
              speedKmh: config.riderSpeedKmh,
            }),
          },
    );
  }

  const fleet = current?.fleet ?? null;
  // The function that an effect returns runs before the next fleet takes over, and when the
  // website is closed.
  useEffect(() => () => fleet?.stopAll(), [fleet]);

  // The server also refuses the tokens at this moment. This spares it the useless requests, even
  // if the page cannot reach the server to ask about the session.
  useEffect(() => {
    if (!fleet || endsAt === null) return;
    const timer = setTimeout(() => fleet.stopAll(), Math.max(0, endsAt - Date.now()));
    return () => clearTimeout(timer);
  }, [fleet, endsAt]);

  return <FleetContext value={fleet}>{children}</FleetContext>;
}
