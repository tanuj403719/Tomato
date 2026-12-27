import { createContext, use, useSyncExternalStore } from "react";
import type { Fleet } from "@/features/rider/simulation/Fleet";
import type {
  RiderSimulator,
  SimulationState,
} from "@/features/rider/simulation/RiderSimulator";

/** Holds the fleet of the running demo session, or null if there is none. */
export const FleetContext = createContext<Fleet | null>(null);

/** Returns the simulated riders. Only for components that need a running demo session. */
export function useFleet(): Fleet {
  const fleet = use(FleetContext);
  if (!fleet) throw new Error("useFleet needs a FleetProvider and a running session");
  return fleet;
}

/**
 * Returns the state of a simulated rider, and draws the component again after every change.
 *
 * `useSyncExternalStore` connects a component with something that lives outside of React. When the
 * component disappears, only the connection ends. The rider keeps riding.
 */
export function useSimulation(simulator: RiderSimulator): SimulationState {
  return useSyncExternalStore(simulator.subscribe, simulator.getState);
}
