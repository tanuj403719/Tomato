import { getOrder, listOrders, updateOrderStatus } from "@/api/orders";
import { countOf } from "@/features/operations/operationsTexts";
import { distanceMeters } from "@/features/rider/simulation/geo";
import {
  acceptAs,
  bringRiders,
  changeAsRestaurant,
  checkAssignment,
  checkLoad,
  deliver,
  findRider,
  formatDistance,
  nameRiders,
  OFFER_LIMIT_SECONDS,
  payOrder,
  placeNewOrder,
  placesNearby,
  readFleet,
  waitForOffers,
} from "@/features/scenarios/blocks";
import { checkPreconditions } from "@/features/scenarios/preconditions";
import type { ScenarioDefinition } from "@/features/scenarios/scenario";
import type {
  ScenarioActor,
  ScenarioCustomer,
  ScenarioRider,
  ScenarioRun,
} from "@/features/scenarios/ScenarioRun";
import type { TrackingView } from "@/features/tracking/TrackingConnection";
import { shortId } from "@/lib/format";
import type { Order, Restaurant } from "@/types/api";

/**
 * Who orders where, and which rider takes it if dispatch asks them. The numbers are positions in the
 * lists of the demo. The first restaurant gets orders of two customers, the first customer orders at
 * two restaurants, and the first rider works for two restaurants.
 */
const PLAN = [
  { customer: 0, restaurant: 0, rider: 0, total: 349 },
  { customer: 1, restaurant: 0, rider: 1, total: 520 },
  { customer: 2, restaurant: 1, rider: 0, total: 275 },
  { customer: 0, restaurant: 2, rider: 2, total: 410 },
];

/** One of the orders with everybody who has to do with it. */
interface Journey {
  order: Order;
  customer: ScenarioCustomer;
  restaurant: ScenarioActor;
  /** The planned rider at first. Dispatch decides who is really asked. */
  rider: ScenarioRider;
}

/** The live connection of a customer to one of their orders. */
interface LiveView {
  journey: Journey;
  read: () => TrackingView;
}

/** Checks that all riders who were asked are close enough to the restaurant of THIS order. */
async function checkDistances(
  run: ScenarioRun,
  { order, restaurant }: Journey,
  askedIds: string[],
) {
  const fleet = await readFleet(run);
  const place = run.area.restaurants.find(({ id }) => id === restaurant.id) as Restaurant;
  const distances = run.riders
    .filter(({ id }) => askedIds.includes(id))
    .map((rider) => {
      const { location } = findRider(fleet, rider);
      return location
        ? distanceMeters(location, { lat: place.latitude, lng: place.longitude })
        : Infinity;
    });
  run.check(
    `Everybody who was asked is near ${restaurant.name}`,
    distances.every((meters) => meters <= run.area.radiusKm * 1000),
    `Order ${shortId(order.id)}: ${distances.map(formatDistance).join(", ")} in a straight line, within ${run.area.radiusKm} km.`,
  );
}

/** Waits until something is true for every live connection. */
function untilAll(
  run: ScenarioRun,
  views: LiveView[],
  label: string,
  isDone: (view: TrackingView, journey: Journey) => boolean,
) {
  return run.until({
    label,
    read: () => Promise.resolve(views.map(({ read }) => read())),
    isDone: (states) =>
      states.every((view, index) => isDone(view, views[index]!.journey)),
    describe: (states) =>
      states
        .map(
          ({ status, state }, index) =>
            `${views[index]!.journey.customer.name}: ${status}, ${state?.status ?? "no state yet"}.`,
        )
        .join(" "),
    everyMs: 250,
  });
}

/** Three customers, three restaurants and three riders at the same time. */
export const multipleActors: ScenarioDefinition = {
  id: "multiple-actors",
  name: "Multiple Customers and Restaurants",
  concept: "Many users at once, and everybody sees only what is theirs",
  description:
    "Three customers place four orders at three restaurants at the same moment. Two customers order at the same restaurant, and one customer orders at two. One rider delivers for two restaurants. Every customer follows their own order live.",
  expectedSeconds: 10,
  maximumSeconds: 240,
  preconditions: ["workers", "free-riders", "time"],
  afterCancelling:
    "The orders stay as they are at that moment. You can finish them in the restaurant and rider portals. Paid orders that no restaurant accepts are cancelled and refunded after the deadline.",
  lesson: [
    "Every customer, restaurant and rider has a token of their own, like a wristband at a festival. The backend reads from it who is asking, and answers only with what belongs to them. Whoever asks for an order of somebody else is refused, even if they know its number.",
    "All orders became ready at the same moment. Dispatch treats each of them separately: it looks for riders around the restaurant of that order. That is why one rider could get offers from different restaurants, up to the limit of three orders.",
    "The live views of the customers come from the same stream of changes, but every connection gets only the messages of its own order.",
  ],
  hasMap: true,
  createSteps: () => {
    let journeys: Journey[];
    let views: LiveView[];
    return [
      checkPreconditions(),
      {
        title: "Bring all three riders online between the restaurants",
        limitSeconds: 30,
        work: async (run) => {
          await bringRiders(run, placesNearby(run));
        },
      },
      {
        title: "Three customers place four orders at the same moment",
        limitSeconds: 20,
        work: async (run) => {
          journeys = await Promise.all(
            PLAN.map(async ({ total, ...numbers }) => {
              const customer = run.customers[numbers.customer]!;
              const restaurant = run.restaurants[numbers.restaurant]!;
              const order = await placeNewOrder(run, customer, {
                restaurant_id: restaurant.id,
                delivery_address: customer.address,
                delivery_location: customer.home,
                total,
              });
              return { order, customer, restaurant, rider: run.riders[numbers.rider]! };
            }),
          );
          for (const { order, customer, restaurant } of journeys) {
            run.note(
              `Order ${shortId(order.id)}`,
              `${customer.name}, ${restaurant.name}`,
            );
          }
        },
      },
      {
        title: "Everybody pays",
        limitSeconds: 20,
        work: async (run) => {
          await Promise.all(
            journeys.map(({ order, customer }) => payOrder(run, order.id, customer)),
          );
        },
      },
      {
        title: "Every restaurant sees only its own orders",
        limitSeconds: 20,
        work: async (run) => {
          for (const restaurant of run.restaurants) {
            const { orders } = await listOrders(restaurant.client, {
              statuses: ["PLACED"],
              cursor: null,
              limit: 50,
            });
            const expected = journeys.filter((each) => each.restaurant === restaurant);
            const mine = expected.filter(({ order }) =>
              orders.some(({ id }) => id === order.id),
            );
            run.check(
              `${restaurant.name} has its new orders, and none of the others`,
              mine.length === expected.length &&
                orders.every(({ restaurant_id }) => restaurant_id === restaurant.id),
              `${countOf(expected.length, "new order")}: ${expected
                .map(({ order }) => shortId(order.id))
                .join(", ")}.`,
            );
          }
          const stranger = run.restaurants[1]!;
          await run.expectRefusal(
            `${stranger.name} cannot accept an order of ${run.restaurant.name}`,
            403,
            () => updateOrderStatus(stranger.client, journeys[0]!.order.id, "ACCEPTED"),
          );
        },
      },
      {
        title: "The restaurants accept, and all four orders become ready at once",
        limitSeconds: 30,
        work: async (run) => {
          for (const status of ["ACCEPTED", "READY"] as const) {
            await Promise.all(
              journeys.map(({ order, restaurant }) =>
                changeAsRestaurant(run, order.id, status, restaurant),
              ),
            );
          }
        },
      },
      {
        title: "Every customer opens the live view of their own order",
        limitSeconds: 30,
        work: async (run) => {
          // One connection for each customer. Browsers allow only six at once for one server.
          views = run.customers.map((customer) => {
            const journey = journeys.find((each) => each.customer === customer)!;
            return { journey, read: run.follow(customer, journey.order.id) };
          });
          const states = await untilAll(
            run,
            views,
            "Waiting for the live connections",
            ({ status }) => status === "live",
          );
          run.check(
            "Everybody gets the state of their own order",
            states.every(
              ({ state }, index) => state?.order_id === views[index]!.journey.order.id,
            ),
            `${countOf(states.length, "live connection")}.`,
          );
          const [first, second] = run.customers;
          await run.expectRefusal(
            `${second!.name} cannot see an order of ${first!.name}`,
            403,
            () => getOrder(second!.client, journeys[0]!.order.id),
          );
        },
      },
      {
        title: "Dispatch finds a rider for each of the four orders",
        limitSeconds: 2 * OFFER_LIMIT_SECONDS,
        work: async (run) => {
          for (const journey of journeys) {
            const offers = await waitForOffers(run, journey.order.id);
            const asked = offers.map(({ rider_id }) => rider_id);
            await checkDistances(run, journey, asked);
            // Whom to ask is the decision of the worker. The plan only chooses among those.
            if (!asked.includes(journey.rider.id)) {
              journey.rider = run.riders.find(({ id }) => id === asked[0])!;
            }
            await acceptAs(run, journey.rider, journey.order.id);
          }
        },
      },
      {
        title: "Verify that every order has exactly one rider",
        limitSeconds: 20,
        work: async (run) => {
          for (const { order, rider } of journeys) {
            await checkAssignment(run, order.id, rider);
          }
          const { riders } = await readFleet(run);
          const loads = riders.map(({ active_orders }) => active_orders);
          run.check(
            "Nobody carries more than allowed, and no order is counted twice",
            riders.every(({ active_orders, capacity }) => active_orders <= capacity) &&
              loads.reduce((sum, load) => sum + load, 0) === journeys.length,
            riders
              .map(({ name, active_orders }) => `${name}: ${active_orders}`)
              .join(", "),
          );
        },
      },
      {
        title: "Every customer sees their own rider live",
        limitSeconds: 40,
        work: async (run) => {
          const states = await untilAll(
            run,
            views,
            "Waiting for the riders to appear in the live views",
            ({ state }, { rider }) =>
              state?.rider_id === rider.id && state.rider_location !== null,
          );
          run.check(
            "Each live view shows the rider of this order, with a position",
            states.every(
              ({ state }, index) => state?.rider_id === views[index]!.journey.rider.id,
            ),
            views
              .map(
                ({ journey }) =>
                  `${journey.customer.name}: ${nameRiders(run, [journey.rider.id])}.`,
              )
              .join(" "),
          );
        },
      },
      {
        title: "The riders deliver all four orders",
        limitSeconds: 40,
        work: async (run) => {
          for (const { order, rider } of journeys) await deliver(run, rider, order.id);
        },
      },
      {
        title: "Verify the live views and the history of every customer",
        limitSeconds: 30,
        work: async (run) => {
          const states = await untilAll(
            run,
            views,
            "Waiting for the last message of the live views",
            ({ status }) => status === "completed",
          );
          run.check(
            "All live views have shown the delivery and are closed",
            states.every(({ state }) => state?.status === "DELIVERED"),
            `Last states: ${states.map(({ state }) => state?.status).join(", ")}.`,
          );
          for (const customer of run.customers) {
            const { orders } = await listOrders(customer.client, {
              statuses: [],
              cursor: null,
              limit: 50,
            });
            const expected = journeys.filter((each) => each.customer === customer);
            run.check(
              `${customer.name} finds only their own orders in the history`,
              orders.every(({ customer_id }) => customer_id === customer.id) &&
                expected.every(
                  ({ order }) =>
                    orders.find(({ id }) => id === order.id)?.status === "DELIVERED",
                ),
              `${countOf(expected.length, "order")} of this scenario, delivered.`,
            );
          }
        },
      },
      {
        title: "Verify that all riders are free again",
        limitSeconds: 15,
        work: async (run) => {
          for (const rider of run.riders) await checkLoad(run, rider, 0);
        },
      },
    ];
  },
};
