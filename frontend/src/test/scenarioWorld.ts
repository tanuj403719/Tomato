import { onTestFinished } from "vitest";
import { Fleet } from "@/features/rider/simulation/Fleet";
import type { ScenarioWorld } from "@/features/scenarios/ScenarioRun";
import { createActors, SESSION_KEY } from "@/features/session/actor";
import { createQueryClient } from "@/lib/queryClient";
import type { FakeBackend } from "@/test/fakeBackend";

/**
 * Starts a demo session and creates everything a scenario runner needs, without any page.
 *
 * Riders send every 5 seconds and ride at 120 km/h, as on the real website.
 */
export function createWorld(backend: FakeBackend): ScenarioWorld {
  const queryClient = createQueryClient();
  const session = backend.startSession();
  queryClient.setQueryData(SESSION_KEY, session);
  const fleet = new Fleet({ intervalMs: 5_000, speedKmh: 120 });
  onTestFinished(() => fleet.stopAll());
  return {
    sessionId: session.id,
    endsAt: Date.now() + session.expires_in_seconds * 1000,
    ...createActors(queryClient, session),
    fleet,
  };
}
