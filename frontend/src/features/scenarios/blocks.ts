import { simulatePayment } from "@/api/demo";
import { ApiError } from "@/api/errors";
import { getFleet, getOrderTrace } from "@/api/operations";
import { placeOrder, updateOrderStatus } from "@/api/orders";
import { acceptRiderOffer, listRiderOffers } from "@/api/riders";
import { serverClock } from "@/api/serverClock";
import { countOf } from "@/features/operations/operationsTexts";
import { distanceMeters, pointAt } from "@/features/rider/simulation/geo";
import {
  ScenarioError,
  type ScenarioRider,
  type ScenarioRun,
} from "@/features/scenarios/ScenarioRun";
import { formatTime, shortId } from "@/lib/format";
import { createUuid } from "@/lib/uuid";
import type { Location, NewOrder, Order } from "@/types/api";
import type { FleetRider, FleetState, OfferTrace } from "@/types/operations";

/*
 * Building blocks that several scenarios share. Each one does something through the API that a
 * person could also do in the portals, and then checks the answer of the backend.
 */

/** Directions in which the three riders wait, so that they surround the restaurant. */
const BEARINGS = [20, 140, 260];
/** Two positions count as the same up to this distance. The backend rounds a little. */
const TOLERANCE_METERS = 5;
/**
 * Time limit for steps in which the dispatch worker has to ask riders. Normally that takes a few
 * hundred milliseconds. But if the worker loses the connection to the database at the wrong moment,
 * the order is reserved for it for up to 30 seconds. After that the search goes on by itself, and a
 * scenario should see that instead of giving up a moment earlier.
 */
export const OFFER_LIMIT_SECONDS = 45;
/** An offer with less time left is not worth starting with. */
const SHORTEST_OFFER_MS = 3_000;

/** Writes a straight distance: "390 m" or "1.50 km". */
export function formatDistance(meters: number): string {
  return meters < 1000 ? `${Math.round(meters)} m` : `${(meters / 1000).toFixed(2)} km`;
}

/**
 * Chooses a place for every rider, by their distance from the restaurant.
 *
 * @param shares - Distances as parts of the search radius. 0.5 is halfway, 1.5 is outside. So the
 *   scenarios also fit to a server with another radius.
 */
export function placesAround(run: ScenarioRun, shares: number[]): Location[] {
  const { restaurant, radiusKm } = run.area;
  return shares.map((share, index) =>
    pointAt(restaurant, BEARINGS[index]!, share * radiusKm * 1000),
  );
}

/** Places close to the restaurant. The first rider is the nearest one: 390, 690 and 990 metres. */
export function placesNearby(run: ScenarioRun): Location[] {
  return placesAround(run, [0.13, 0.23, 0.33]);
}

/** Where the customer of a scenario lives: 450 metres from the restaurant with a radius of 3 km. */
function customerPlace(run: ScenarioRun): Location {
  const { restaurant, radiusKm } = run.area;
  return pointAt(restaurant, 200, 0.15 * radiusKm * 1000);
}

/** Reads the riders. Fails if the backend cannot say who is online: guessing would prove nothing. */
export async function readFleet(run: ScenarioRun): Promise<FleetState> {
  const fleet = await getFleet(run.sessionId, run.signal);
  if (!fleet.is_presence_known) {
    throw new ScenarioError("Redis does not answer, so nobody knows who is online.");
  }
  return fleet;
}

/** Finds a rider in the answer of the backend. */
export function findRider(fleet: FleetState, rider: ScenarioRider): FleetRider {
  const found = fleet.riders.find(({ id }) => id === rider.id);
  if (!found) throw new ScenarioError(`The backend does not know ${rider.name}.`);
  return found;
}

/** Straight distance between a rider and the restaurant, from the position the backend has stored. */
export function distanceToRestaurant(run: ScenarioRun, rider: FleetRider): number {
  return rider.location ? distanceMeters(rider.location, run.area.restaurant) : Infinity;
}

/** Whether the backend has a rider online at a place. */
function isAt(rider: FleetRider, place: Location): boolean {
  return (
    rider.is_online === true &&
    rider.location !== null &&
    distanceMeters(rider.location, place) <= TOLERANCE_METERS
  );
}

/** Says who is online, and why a phone cannot send at the moment. */
function describeFleet(run: ScenarioRun, fleet: FleetState): string {
  const online = fleet.riders.filter(({ is_online }) => is_online).length;
  const problems = run.riders.flatMap(({ name, simulator }) => {
    const { problem } = simulator.getState();
    return problem ? [`${name}: ${problem}`] : [];
  });
  return [`${online} of 3 riders are online.`, ...problems].join(" ");
}

/**
 * Puts the riders at their places, switches their simulated phones on, and waits until the BACKEND
 * has them there. That our own simulator is running proves nothing.
 *
 * @returns The riders as the backend sees them.
 */
export async function bringRiders(
  run: ScenarioRun,
  places: Location[],
): Promise<FleetState> {
  const before = run.riders.map(({ simulator }) => simulator.getState().confirmed);
  run.riders.forEach(({ simulator }, index) => {
    simulator.jumpTo(places[index]!);
    simulator.start();
  });
  const fleet = await run.until({
    label: "Waiting until the backend has received all positions",
    read: () => readFleet(run),
    isDone: (state) =>
      run.riders.every(
        (rider, index) =>
          // An old position at the same place would also look right.
          rider.simulator.getState().confirmed !== before[index] &&
          isAt(findRider(state, rider), places[index]!),
      ),
    describe: (state) => describeFleet(run, state),
  });
  run.check(
    "The backend considers all three riders online",
    fleet.riders.every(({ is_online }) => is_online === true),
    fleet.riders
      .map(
        ({ name, last_seen_at }) =>
          `${name}: last location at ${last_seen_at ? formatTime(last_seen_at) : "?"}.`,
      )
      .join(" "),
  );
  return fleet;
}

/**
 * The order that a scenario places.
 *
 * @param changes - What is different from an ordinary order at the first restaurant.
 */
export function createOrderBody(
  run: ScenarioRun,
  changes: Partial<NewOrder> = {},
): NewOrder {
  return {
    restaurant_id: run.restaurant.id,
    delivery_address: `Demo scenario “${run.scenario.name}”`,
    delivery_location: customerPlace(run),
    total: 349,
    ...changes,
  };
}

/** Places an order, as the first customer unless another one is named. */
export async function placeNewOrder(
  run: ScenarioRun,
  customer = run.customer,
  changes: Partial<NewOrder> = {},
): Promise<Order> {
  const { order, status } = await placeOrder(
    customer.client,
    createOrderBody(run, changes),
    createUuid(),
  );
  run.addOrder(order.id, customer);
  run.check(
    "The backend has stored a new order",
    status === 201 && order.status === "PLACED" && order.customer_id === customer.id,
    `HTTP ${status}: order ${shortId(order.id)} of ${customer.name} is ${order.status}.`,
  );
  return order;
}

/**
 * Pays as the customer who has placed the order. The server signs a payment event with the price from its own database and
 * passes it to the same code that handles real payment messages.
 */
export async function payOrder(
  run: ScenarioRun,
  orderId: string,
  customer = run.customer,
): Promise<Order> {
  const order = await simulatePayment(customer.client, orderId);
  run.check(
    "The payment is verified and stored",
    order.payment_status === "SUCCEEDED" && order.paid_at !== null,
    `Order ${shortId(orderId)}: payment ${order.payment_status}${order.paid_at ? ` at ${formatTime(order.paid_at)}` : ""}.`,
  );
  return order;
}

/** Moves an order to its next status, as its restaurant. */
export async function changeAsRestaurant(
  run: ScenarioRun,
  orderId: string,
  status: "ACCEPTED" | "READY",
  restaurant = run.restaurant,
): Promise<Order> {
  const order = await updateOrderStatus(restaurant.client, orderId, status);
  run.check(
    `The order is ${status}`,
    order.status === status,
    `Order ${shortId(orderId)} is ${order.status} since ${formatTime(order.updated_at)}.`,
  );
  return order;
}

/** Brings a new order all the way to READY: placed, paid, accepted, cooked. */
export async function prepareReadyOrder(run: ScenarioRun): Promise<Order> {
  const { id } = await placeNewOrder(run);
  await payOrder(run, id);
  await changeAsRestaurant(run, id, "ACCEPTED");
  return changeAsRestaurant(run, id, "READY");
}

/** Names riders by their IDs: "Demo Rider 1 and Demo Rider 3". */
export function nameRiders(run: ScenarioRun, riderIds: string[]): string {
  const names = run.riders
    .filter(({ id }) => riderIds.includes(id))
    .map(({ name }) => name);
  return new Intl.ListFormat("en-GB").format(names) || "nobody";
}

/**
 * Waits until the dispatch worker has asked riders. The scenario only watches: who is asked, and
 * when, is decided by the worker alone.
 *
 * @param known - Offers from earlier, which do not count.
 * @returns The new offers that are still open.
 */
export async function waitForOffers(
  run: ScenarioRun,
  orderId: string,
  known: OfferTrace[] = [],
): Promise<OfferTrace[]> {
  const old = new Set(known.map(({ id }) => id));
  /** Leaves only new offers that somebody can still accept. */
  const findNew = (offers: OfferTrace[]) =>
    offers.filter(
      ({ id, status, expires_at }) =>
        status === "PENDING" &&
        !old.has(id) &&
        Date.parse(expires_at) - serverClock.toServerTime() > SHORTEST_OFFER_MS,
    );
  const { offers } = await run.until({
    label: "Waiting for the dispatch worker to ask riders",
    read: () => getOrderTrace(run.sessionId, orderId, run.signal),
    isDone: (trace) => findNew(trace.offers).length > 0,
    describe: ({ event, search }) =>
      !event?.published_at
        ? "The event is still in the outbox."
        : !search
          ? "The event is in the Redis Stream."
          : "The worker is looking for a rider.",
  });
  const open = findNew(offers);
  run.check(
    "The dispatch worker has made real offers",
    open.length > 0,
    `${countOf(open.length, "offer")}, to ${nameRiders(
      run,
      open.map(({ rider_id }) => rider_id),
    )}, at ${formatTime(open[0]!.offered_at)}.`,
  );
  return open;
}

/** Accepts the offer for an order on the phone of a rider, and checks who got the order. */
export async function acceptAs(run: ScenarioRun, rider: ScenarioRider, orderId: string) {
  const offers = await listRiderOffers(rider.client, rider.id);
  const offer = run.checkFound(
    `${rider.name} sees the offer on their phone`,
    offers.find(({ order_id }) => order_id === orderId),
    `${countOf(offers.length, "open offer")}.`,
  );
  const answer = await acceptRiderOffer(rider.client, rider.id, offer.offer_id);
  run.check(
    `${rider.name} gets the order`,
    answer.rider_id === rider.id && answer.status === "ACCEPTED",
    `Offer ${answer.status} for order ${shortId(answer.order_id)}.`,
  );
}

/** Checks in the database that exactly one rider has an order, and that it is the expected one. */
export async function checkAssignment(
  run: ScenarioRun,
  orderId: string,
  rider: ScenarioRider,
) {
  const { order, offers } = await getOrderTrace(run.sessionId, orderId, run.signal);
  const accepted = offers.filter(({ status }) => status === "ACCEPTED");
  const open = offers.filter(({ status }) => status === "PENDING");
  run.check(
    "Exactly one offer was accepted, and no other one is open",
    accepted.length === 1 && open.length === 0,
    `Of ${countOf(offers.length, "offer")}, ${accepted.length} accepted and ${open.length} open.`,
  );
  run.check(
    `The order belongs to ${rider.name}`,
    order.rider_id === rider.id && accepted[0]!.rider_id === rider.id,
    `Order ${shortId(orderId)} is ${order.dispatch_status} to ${nameRiders(run, [
      order.rider_id ?? "",
    ])}.`,
  );
}

/** Checks how many orders a rider carries, as counted by the backend. */
export async function checkLoad(
  run: ScenarioRun,
  rider: ScenarioRider,
  expected: number,
) {
  const { active_orders, capacity, free_capacity } = findRider(
    await readFleet(run),
    rider,
  );
  run.check(
    `${rider.name} carries ${countOf(expected, "order")}`,
    active_orders === expected && free_capacity === capacity - expected,
    `${active_orders} of ${capacity}, ${free_capacity} free.`,
  );
}

/** Lets a rider ride somewhere, and waits until the backend has seen them arrive. */
export async function rideTo(
  run: ScenarioRun,
  rider: ScenarioRider,
  label: string,
  place: Location,
) {
  rider.simulator.rideTo({ label, location: place });
  const there = await run.until({
    label: `${rider.name} is riding to ${label}`,
    read: async () => findRider(await readFleet(run), rider),
    isDone: (state) => isAt(state, place),
    describe: ({ location }) =>
      location
        ? `${formatDistance(distanceMeters(location, place))} left, in a straight line.`
        : "No position yet.",
    everyMs: 2000,
  });
  run.check(
    `The backend has seen ${rider.name} at ${label}`,
    isAt(there, place),
    `Last location at ${there.last_seen_at ? formatTime(there.last_seen_at) : "?"}.`,
  );
}

/** Moves an order to its next status, as its rider. */
export async function changeAsRider(
  run: ScenarioRun,
  rider: ScenarioRider,
  orderId: string,
  status: "PICKED_UP" | "DELIVERED",
): Promise<Order> {
  const order = await updateOrderStatus(rider.client, orderId, status);
  run.check(
    `Order ${shortId(orderId)} is ${status}`,
    order.status === status,
    `Changed by ${rider.name} at ${formatTime(order.updated_at)}.`,
  );
  return order;
}

/**
 * Hands an order over without the ride. The backend does not ask where the rider is, and watching
 * the same ride in every scenario would only take time.
 */
export async function deliver(run: ScenarioRun, rider: ScenarioRider, orderId: string) {
  await changeAsRider(run, rider, orderId, "PICKED_UP");
  await changeAsRider(run, rider, orderId, "DELIVERED");
}

/** Whether an error is a refusal with this HTTP status. */
export function isRefusal(error: unknown, status: number): error is ApiError {
  return error instanceof ApiError && error.status === status;
}
