import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { FleetProvider } from "@/features/rider/simulation/FleetProvider";
import { ScenarioProvider } from "@/features/scenarios/ScenarioProvider";
import { DemoSessionProvider } from "@/features/session/DemoSessionProvider";

/**
 * Everything that must outlive a single page: the store for answers of the backend, the demo
 * session, the simulated riders, and the demo scenario that is running. The tests use the same
 * component as the real website.
 */
export function AppProviders({
  queryClient,
  children,
}: {
  queryClient: QueryClient;
  children: ReactNode;
}) {
  return (
    <QueryClientProvider client={queryClient}>
      <DemoSessionProvider>
        <FleetProvider>
          <ScenarioProvider>{children}</ScenarioProvider>
        </FleetProvider>
      </DemoSessionProvider>
    </QueryClientProvider>
  );
}
