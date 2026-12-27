import { sendRiderLocation } from "@/api/riders";
import { startPosition } from "@/features/rider/simulation/geo";
import { RiderSimulator } from "@/features/rider/simulation/RiderSimulator";
import type { RiderActor } from "@/features/session/actor";
import type { Location } from "@/types/api";

/** How the riders of a fleet move. */
interface FleetOptions {
  intervalMs: number;
  speedKmh: number;
}

/**
 * The simulated riders of one demo session. Each has a simulator and a token of their own, so what
 * happens to one of them has no effect on the others.
 */
export class Fleet {
  private readonly simulators = new Map<string, RiderSimulator>();
  private readonly options: FleetOptions;

  constructor(options: FleetOptions) {
    this.options = options;
  }

  /**
   * Returns the simulator of a rider and creates it if there is none yet. Asking again always gives
   * the same one, so drawing a page twice can never lead to two simulations of one rider.
   *
   * @param rider - The rider. Requests are sent with their own client.
   * @param index - Number of the rider, which decides where they start.
   * @param near - Place near which they start.
   */
  get(rider: RiderActor, index: number, near: Location): RiderSimulator {
    const known = this.simulators.get(rider.id);
    if (known) return known;
    const { intervalMs, speedKmh } = this.options;
    const simulator = new RiderSimulator({
      start: startPosition(near, index),
      intervalMs,
      metersPerStep: ((speedKmh * 1000) / 3_600_000) * intervalMs,
      send: (location, signal) =>
        sendRiderLocation(rider.client, rider.id, location, signal),
    });
    this.simulators.set(rider.id, simulator);
    return simulator;
  }

  /** Ends all simulations. */
  stopAll() {
    this.simulators.forEach((simulator) => simulator.stop());
  }
}
