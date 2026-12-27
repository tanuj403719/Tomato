import type { AxiosInstance } from "axios";
import { getRestaurants } from "@/api/demo";
import { ApiError } from "@/api/errors";
import { getFleet } from "@/api/operations";
import { serverClock } from "@/api/serverClock";
import { config } from "@/config";
import type { Fleet } from "@/features/rider/simulation/Fleet";
import type { RiderSimulator } from "@/features/rider/simulation/RiderSimulator";
import { addCall, recordCalls } from "@/features/scenarios/recordCalls";
import {
  currentStep,
  type RunState,
  type ScenarioDefinition,
  type StepState,
} from "@/features/scenarios/scenario";
import type { Actor, DemoActors } from "@/features/session/actor";
import {
  TrackingConnection,
  type TrackingView,
} from "@/features/tracking/TrackingConnection";
import type { Location, Restaurant } from "@/types/api";

/** Everything that exists outside of a scenario. All of it belongs to one demo session. */
export interface ScenarioWorld extends DemoActors {
  sessionId: string;
  /** End of the session by the clock of this computer, in milliseconds. */
  endsAt: number;
  /** The same simulated riders as in the rider portal. */
  fleet: Fleet;
}

/** A customer or a restaurant as a scenario sees them. */
export interface ScenarioActor {
  id: string;
  name: string;
  /** Sends requests with the token of exactly this actor. */
  client: AxiosInstance;
}

/** A customer with their home. */
export interface ScenarioCustomer extends ScenarioActor {
  /** Position among the three, starting with 1, as in the address of their pages. */
  number: number;
  address: string;
  home: Location;
}

/** A rider with their simulated phone. */
export interface ScenarioRider extends ScenarioActor {
  simulator: RiderSimulator;
}

/** Where a scenario takes place. */
export interface ScenarioArea {
  /** Place of the first restaurant. Most scenarios need only this one. */
  restaurant: Location;
  /** Public details of all restaurants. */
  restaurants: Restaurant[];
  /** How far from the restaurant dispatch looks for riders, as configured on the server. */
  radiusKm: number;
  /** A rider without a location for this long counts as offline, as configured on the server. */
  onlineSeconds: number;
}

/** Three of a kind, as every demo session has them. */
type Trio<T> = readonly [T, T, T];

/** Makes sure that there are really three. From here on, TypeScript also knows it. */
function toTrio<T>(actors: T[], what: string): Trio<T> {
  const [first, second, third] = actors;
  if (!first || !second || !third) {
    throw new ScenarioError(`This demo does not have three ${what}.`);
  }
  return [first, second, third];
}

/** Something was not as it should be. The message is written for the visitor. */
export class ScenarioError extends Error {}

/** What `until` needs to know. */
interface WaitOptions<T> {
  /** What we are waiting for, for the visitor. */
  label: string;
  /** Asks the backend. */
  read: () => Promise<T>;
  /** Whether the answer is the one we are waiting for. */
  isDone: (answer: T) => boolean;
  /** Says in words what the latest answer means. */
  describe: (answer: T) => string;
  /** End of the time by the clock of the server, for a countdown. */
  endsAt?: number | null;
  everyMs?: number;
}

/**
 * The toolbox of a running scenario. A new one is made for every run.
 *
 * A step gets nothing else. So everything it does is ended with the run, is written down for the
 * visitor, and is sent with the token of the actor who would do it in real life.
 */
export class ScenarioRun {
  readonly scenario: ScenarioDefinition;
  readonly sessionId: string;
  readonly endsAt: number;
  /** Is aborted when the run ends, for whatever reason. Ends requests and pauses. */
  readonly signal: AbortSignal;
  /** The people and restaurants. Their clients write down every answer. */
  readonly customers: ScenarioCustomer[];
  readonly restaurants: ScenarioActor[];

  private readonly world: ScenarioWorld;
  private readonly write: (change: (run: RunState) => RunState) => void;
  private place: ScenarioArea | null = null;
  private trio: Trio<ScenarioRider> | null = null;
  /** Riders who were already on their way when we came. */
  private readonly runningBefore = new Set<RiderSimulator>();

  /**
   * @param scenario - What is played.
   * @param world - The demo session.
   * @param signal - Ends everything.
   * @param write - Changes what the page shows.
   */
  constructor(
    scenario: ScenarioDefinition,
    world: ScenarioWorld,
    signal: AbortSignal,
    write: (change: (run: RunState) => RunState) => void,
  ) {
    this.scenario = scenario;
    this.world = world;
    this.sessionId = world.sessionId;
    this.endsAt = world.endsAt;
    this.signal = signal;
    this.write = write;
    this.customers = world.customers.map((customer, index) => ({
      id: customer.id,
      name: customer.name,
      number: index + 1,
      address: customer.address,
      home: customer.location,
      client: this.createClient(customer, customer.name),
    }));
    this.restaurants = world.restaurants.map((restaurant) => ({
      id: restaurant.id,
      name: restaurant.name,
      client: this.createClient(restaurant, restaurant.name),
    }));
  }

  /** The first customer. Most scenarios need only this one. */
  get customer(): ScenarioCustomer {
    return this.customers[0]!;
  }

  /** The first restaurant. Most scenarios need only this one. */
  get restaurant(): ScenarioActor {
    return this.restaurants[0]!;
  }

  /** Where the scenario takes place. */
  get area(): ScenarioArea {
    if (!this.place) throw new Error("The area is known only after openArea()");
    return this.place;
  }

  /** The riders, always in the same sequence. */
  get riders(): Trio<ScenarioRider> {
    if (!this.trio) throw new Error("The riders are known only after openArea()");
    return this.trio;
  }

  /** Asks where the restaurants are and which rules the server uses, and takes over the riders. */
  async openArea(): Promise<void> {
    const [restaurants, fleet] = await Promise.all([
      getRestaurants(this.signal),
      getFleet(this.sessionId, this.signal),
    ]);
    const restaurant = restaurants.find(({ id }) => id === this.restaurant.id);
    if (!restaurant) throw new ScenarioError("The backend does not know the restaurant.");
    const location = { lat: restaurant.latitude, lng: restaurant.longitude };
    this.place = {
      restaurant: location,
      restaurants,
      radiusKm: fleet.search_radius_km,
      onlineSeconds: fleet.online_timeout_seconds,
    };
    const riders = this.world.riders.map((rider, index) => {
      const simulator = this.world.fleet.get(rider, index, location);
      if (simulator.getState().status === "running") this.runningBefore.add(simulator);
      const { id, name } = rider;
      return { id, name, simulator, client: this.createClient(rider, name) };
    });
    this.trio = toTrio(riders, "riders");
  }

  /**
   * Gives the riders back. Those who were already on their way before keep sending their location,
   * and all others stop. Nobody continues a ride that belongs to this run.
   */
  release() {
    for (const { simulator } of this.trio ?? []) {
      simulator.halt();
      if (!this.runningBefore.has(simulator)) simulator.pause();
    }
  }

  /**
   * Writes down whether something is true, and ends the run if it is not.
   *
   * @param label - What should be true.
   * @param hasPassed - Whether it is.
   * @param evidence - What the backend has really answered.
   */
  check(label: string, hasPassed: boolean, evidence: string) {
    this.signal.throwIfAborted();
    this.writeStep((step) => ({
      ...step,
      checks: [...step.checks, { label, hasPassed, evidence }],
    }));
    if (!hasPassed) throw new ScenarioError(`${label}: this is not true. ${evidence}`);
  }

  /**
   * Checks that something was found.
   *
   * @returns The same value. From here on, TypeScript also knows that it exists.
   */
  checkFound<T>(label: string, value: T | null | undefined, evidence: string): T {
    this.check(label, value !== null && value !== undefined, evidence);
    return value as T;
  }

  /**
   * Sends a request that the backend must refuse, and checks that it does.
   *
   * @param status - HTTP status that the refusal must have.
   */
  async expectRefusal(label: string, status: number, send: () => Promise<unknown>) {
    let answer: ApiError | null = null;
    try {
      await send();
    } catch (error) {
      // Without an answer, nobody knows what the backend thinks. That is not a refusal.
      if (!(error instanceof ApiError) || error.status === null) throw error;
      answer = error;
    }
    this.check(
      label,
      answer?.status === status,
      answer ? `HTTP ${answer.status}: ${answer.message}` : "It was not refused.",
    );
  }

  /** Shows a value that the scenario is about. The same name again replaces it. */
  note(name: string, value: string) {
    this.write((run) => {
      const index = run.facts.findIndex((fact) => fact.name === name);
      const fact = { name, value };
      const facts = index < 0 ? [...run.facts, fact] : run.facts.with(index, fact);
      return { ...run, facts };
    });
  }

  /** Remembers an order, so the page can link to it. */
  addOrder(orderId: string, customer = this.customer) {
    const order = { id: orderId, customerNumber: customer.number };
    this.write((run) => ({ ...run, orders: [...run.orders, order] }));
  }

  /**
   * Opens the live connection of a customer to an order, as the page of the order does it. It is
   * closed when the run ends.
   *
   * @returns A function that tells what has arrived so far.
   */
  follow(customer: ScenarioCustomer, orderId: string): () => TrackingView {
    const actor = this.world.customers.find(({ id }) => id === customer.id)!;
    let view: TrackingView = { status: "connecting", state: null };
    const connection = new TrackingConnection({
      orderId,
      baseUrl: config.apiBaseUrl,
      connectTimeoutMs: config.apiTimeoutMs,
      getAccessToken: actor.getAccessToken,
      onChange: (next) => (view = next),
    });
    this.signal.addEventListener("abort", () => connection.stop(), { once: true });
    void connection.run();
    return () => view;
  }

  /** Waits. Ends at once when the run ends. */
  sleep(milliseconds: number): Promise<void> {
    const { signal } = this;
    return new Promise((resolve, reject) => {
      signal.throwIfAborted();
      /** The run has ended. */
      const stop = () => {
        clearTimeout(timer);
        reject(signal.reason as Error);
      };
      const timer = setTimeout(() => {
        signal.removeEventListener("abort", stop);
        resolve();
      }, milliseconds);
      signal.addEventListener("abort", stop, { once: true });
    });
  }

  /**
   * Waits for a moment by the clock of the server, and shows a countdown.
   *
   * @param moment - In milliseconds since 1970. If it is over already, nothing happens.
   */
  async waitUntil(label: string, moment: number): Promise<void> {
    const waiting = { label, endsAt: moment, latest: null };
    this.write((run) => ({ ...run, waiting }));
    await this.sleep(Math.max(0, moment - serverClock.toServerTime()));
    this.write((run) => ({ ...run, waiting: null }));
  }

  /**
   * Asks the backend again and again until the answer is the one we are waiting for.
   *
   * It looks endless, but it is not: when the time limit of the step is over, the signal ends the
   * request and the pause. If the server cannot be reached for a moment, it asks again. That is
   * safe, because only reading is repeated here.
   *
   * @returns The answer that was accepted.
   */
  async until<T>({
    label,
    read,
    isDone,
    describe,
    endsAt = null,
    everyMs = 1000,
  }: WaitOptions<T>): Promise<T> {
    let latest: string | null = null;
    for (;;) {
      this.write((run) => ({ ...run, waiting: { label, endsAt, latest } }));
      try {
        const answer = await read();
        if (isDone(answer)) {
          this.write((run) => ({ ...run, waiting: null }));
          return answer;
        }
        latest = describe(answer);
      } catch (error) {
        if (!(error instanceof ApiError) || !error.isTemporary) throw error;
        latest = error.message;
      }
      await this.sleep(everyMs);
    }
  }

  /** Creates a client for an actor that writes every answer into the current step. */
  private createClient(actor: Actor, who: string): AxiosInstance {
    return recordCalls(actor.createClient(), who, this.signal, (call) =>
      this.writeStep((step) => ({ ...step, calls: addCall(step.calls, call) })),
    );
  }

  /** Changes the step that is running. */
  private writeStep(change: (step: StepState) => StepState) {
    this.write((run) => {
      const index = currentStep(run);
      return { ...run, steps: run.steps.with(index, change(run.steps[index]!)) };
    });
  }
}
