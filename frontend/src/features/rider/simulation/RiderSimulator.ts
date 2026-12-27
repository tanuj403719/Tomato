import { toApiError } from "@/api/errors";
import {
  distanceMeters,
  moveTowards,
  toValidLocation,
} from "@/features/rider/simulation/geo";
import type { Location, RiderLocationUpdate } from "@/types/api";

/** Where a rider is going. */
export interface Destination {
  /** For people, for example "Demo Restaurant 1". */
  label: string;
  location: Location;
}

/** What the page can show about a simulated rider. A new object is made for every change. */
export interface SimulationState {
  /** `idle`: never started. `paused`: started before, and sends nothing now. */
  status: "idle" | "running" | "paused";
  /** Where the simulated rider is. The backend may not know it yet. */
  position: Location;
  destination: Destination | null;
  /** The last position that the backend has confirmed, with the time of the server. */
  confirmed: RiderLocationUpdate | null;
  /** Why the last attempt failed, or null if it worked. */
  problem: string | null;
}

/** What a simulator needs. */
interface RiderSimulatorOptions {
  /** First position. */
  start: Location;
  /** Pause between the beginnings of two updates, in milliseconds. */
  intervalMs: number;
  /** How far the rider gets between two updates. */
  metersPerStep: number;
  /** Sends a position to the backend. */
  send: (location: Location, signal: AbortSignal) => Promise<RiderLocationUpdate>;
}

/**
 * Plays the phone of one rider: it moves a point across the map and reports it regularly.
 *
 * It is an ordinary class and not a component. Components come and go when somebody opens another
 * page or chooses another rider, but the rider must keep riding.
 *
 * Only one timer exists at any time, and the next one is set when the answer has arrived. A slow
 * network can therefore never lead to several requests at once. `setInterval` would not wait.
 */
export class RiderSimulator {
  private state: SimulationState;
  private readonly options: RiderSimulatorOptions;
  private readonly listeners = new Set<() => void>();
  private timer: ReturnType<typeof setTimeout> | undefined;
  /** Belongs to the request that is on its way, if there is one. */
  private request: AbortController | null = null;

  constructor(options: RiderSimulatorOptions) {
    this.options = options;
    this.state = {
      status: "idle",
      position: toValidLocation(options.start),
      destination: null,
      confirmed: null,
      problem: null,
    };
  }

  /** Returns the current state. Same object until something changes, as React expects. */
  readonly getState = (): SimulationState => this.state;

  /**
   * Calls a function after every change.
   *
   * @returns A function that ends this.
   */
  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  /** Starts or continues. The first position is sent at once. Calling it twice changes nothing. */
  start() {
    if (this.state.status === "running") return;
    this.change({ status: "running", problem: null });
    // An answer from before the pause may still be missing. Its end continues the loop.
    if (!this.request) void this.step();
  }

  /**
   * Stops sending. The rider stays where they are.
   *
   * The backend does not notice it at once: it considers the rider online until 60 seconds after
   * the last position. A request that is already on its way is not taken back.
   */
  pause() {
    if (this.state.status !== "running") return;
    this.clearTimer();
    this.change({ status: "paused" });
  }

  /** Puts the rider somewhere else at once, as chosen on the map. */
  jumpTo(location: Location) {
    this.change({ position: toValidLocation(location), destination: null });
    this.hurry();
  }

  /** Lets the rider ride to a place, and starts the simulation if necessary. */
  rideTo(destination: Destination) {
    this.change({
      destination: { ...destination, location: toValidLocation(destination.location) },
    });
    this.start();
  }

  /** Ends a ride. The rider stays where they are, and keeps sending if they did before. */
  halt() {
    if (this.state.destination) this.change({ destination: null });
  }

  /**
   * Takes over the position that the backend remembers, for example after a reload of the page.
   * Otherwise the rider would jump back to the start in the middle of a delivery.
   */
  adopt(location: Location) {
    if (this.state.status === "idle" && !this.state.confirmed) {
      this.change({ position: toValidLocation(location) });
    }
  }

  /** Ends everything, also a request on its way. Used when the demo session is over. */
  stop() {
    this.clearTimer();
    this.request?.abort();
    this.request = null;
    if (this.state.status === "running") this.change({ status: "paused" });
  }

  /** Sends the next update now instead of later. */
  private hurry() {
    if (this.state.status !== "running" || this.request) return;
    this.clearTimer();
    void this.step();
  }

  /** Moves the rider, sends the position, and plans the next step. */
  private async step() {
    const startedAt = Date.now();
    const request = new AbortController();
    this.request = request;
    const { position: before, destination, confirmed } = this.state;
    // The first update only says where the rider is. They move from the second one on.
    const next =
      destination && confirmed
        ? moveTowards(before, destination.location, this.options.metersPerStep)
        : before;
    try {
      const update = await this.options.send(next, request.signal);
      if (request.signal.aborted) return;
      // Somebody may have moved the rider or chosen another destination while we waited.
      const wasMoved = this.state.position !== before;
      const hasArrived =
        this.state.destination !== null &&
        !wasMoved &&
        distanceMeters(next, this.state.destination.location) < 1;
      this.change({
        confirmed: update,
        problem: null,
        ...(!wasMoved && { position: next }),
        ...(hasArrived && { destination: null }),
      });
    } catch (error) {
      if (request.signal.aborted) return;
      // The rider stays where they are, because the backend has not confirmed the move.
      this.change({ problem: toApiError(error).message });
    }
    this.request = null;
    if (this.state.status !== "running") return;
    const rest = this.options.intervalMs - (Date.now() - startedAt);
    this.timer = setTimeout(() => void this.step(), Math.max(0, rest));
  }

  /** Forgets the next step. */
  private clearTimer() {
    clearTimeout(this.timer);
    this.timer = undefined;
  }

  /** Changes the state and tells everybody who listens. */
  private change(changes: Partial<SimulationState>) {
    this.state = { ...this.state, ...changes };
    this.listeners.forEach((listener) => listener());
  }
}
