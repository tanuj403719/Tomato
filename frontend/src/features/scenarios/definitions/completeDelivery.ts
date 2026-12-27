import { getOrderTrace } from "@/api/operations";
import { countOf } from "@/features/operations/operationsTexts";
import { LIFECYCLE } from "@/features/orders/orderStatus";
import {
  acceptAs,
  bringRiders,
  changeAsRestaurant,
  changeAsRider,
  checkAssignment,
  checkLoad,
  OFFER_LIMIT_SECONDS,
  payOrder,
  placeNewOrder,
  placesNearby,
  readFleet,
  rideTo,
  waitForOffers,
} from "@/features/scenarios/blocks";
import { checkPreconditions } from "@/features/scenarios/preconditions";
import type { ScenarioDefinition } from "@/features/scenarios/scenario";
import type { ScenarioRider } from "@/features/scenarios/ScenarioRun";
import { formatMilliseconds, formatTime } from "@/lib/format";
import type { Order } from "@/types/api";
import type { OfferTrace } from "@/types/operations";

/** The main demonstration: one order on its whole way, with every part of the system involved. */
export const completeDelivery: ScenarioDefinition = {
  id: "complete-delivery",
  name: "Complete Delivery Journey",
  concept: "An event-driven workflow across several programs",
  description:
    "One order travels from the customer to the restaurant, through the search for a rider, and to the front door. Every step is a real request, and every result is read back from the backend.",
  expectedSeconds: 35,
  maximumSeconds: 240,
  preconditions: ["workers", "free-riders", "time"],
  afterCancelling:
    "The order stays as it is at that moment. If a rider has it already, you can finish it in the rider portal.",
  lesson: [
    "Five programs worked together, and none of them called the next one directly. The API stored the READY status and an event in the same database transaction. That is the transactional outbox: either both are stored or none of them, so no order can be forgotten.",
    "The outbox publisher then passed the event to a Redis Stream, the dispatch worker read it there and asked the nearby riders. If one of these programs is down, the event simply waits.",
    "The riders on the map moved at 120 km/h and in a straight line, so that you did not have to wait as long as for a real delivery. Everything else was not accelerated.",
  ],
  hasMap: true,
  createSteps: () => {
    let order: Order;
    let offers: OfferTrace[];
    let rider: ScenarioRider;
    return [
      checkPreconditions(),
      {
        title: "Start the simulated phones of all three riders",
        limitSeconds: 30,
        work: async (run) => {
          await bringRiders(run, placesNearby(run));
        },
      },
      {
        title: "Verify that the riders are online",
        limitSeconds: 15,
        work: async (run) => {
          const fleet = await readFleet(run);
          run.check(
            "All of them are online and free",
            fleet.riders.every(
              ({ is_online, active_orders }) => is_online === true && active_orders === 0,
            ),
            fleet.riders
              .map((state) => `${state.name}: ${state.free_capacity} places free.`)
              .join(" "),
          );
        },
      },
      {
        title: "The customer places an order",
        limitSeconds: 15,
        work: async (run) => {
          order = await placeNewOrder(run);
        },
      },
      {
        title: "The customer pays",
        limitSeconds: 15,
        work: async (run) => {
          await payOrder(run, order.id);
        },
      },
      {
        title: "The restaurant accepts the order",
        limitSeconds: 15,
        work: async (run) => {
          await changeAsRestaurant(run, order.id, "ACCEPTED");
        },
      },
      {
        title: "The food is ready, which starts the search for a rider",
        limitSeconds: 15,
        work: async (run) => {
          await changeAsRestaurant(run, order.id, "READY");
        },
      },
      {
        title: "Wait for the offers of the dispatch worker",
        limitSeconds: OFFER_LIMIT_SECONDS,
        work: async (run) => {
          offers = await waitForOffers(run, order.id);
        },
      },
      {
        title: "A rider accepts the offer",
        limitSeconds: 15,
        work: async (run) => {
          rider = run.checkFound(
            "The offer belongs to one of our riders",
            run.riders.find(({ id }) => offers.some((offer) => offer.rider_id === id)),
            `${offers.length} of 3 riders were asked.`,
          );
          await acceptAs(run, rider, order.id);
        },
      },
      {
        title: "Verify that exactly one rider has the order",
        limitSeconds: 15,
        work: (run) => checkAssignment(run, order.id, rider),
      },
      {
        title: "The rider rides to the restaurant",
        limitSeconds: 60,
        work: (run) => rideTo(run, rider, "the restaurant", run.area.restaurant),
      },
      {
        title: "The rider picks the order up",
        limitSeconds: 15,
        work: async (run) => {
          await changeAsRider(run, rider, order.id, "PICKED_UP");
        },
      },
      {
        title: "The rider rides to the customer",
        limitSeconds: 60,
        work: (run) => rideTo(run, rider, "the customer", order.delivery_location),
      },
      {
        title: "The rider hands the order over",
        limitSeconds: 15,
        work: async (run) => {
          await changeAsRider(run, rider, order.id, "DELIVERED");
        },
      },
      {
        title: "Verify the complete history in the database",
        limitSeconds: 15,
        work: async (run) => {
          const trace = await getOrderTrace(run.sessionId, order.id, run.signal);
          const { history, event, search } = trace;
          run.check(
            "The order went through every status, in the right sequence",
            history.map(({ status }) => status).join() === LIFECYCLE.join(),
            history
              .map(({ status, changed_at }) => `${status} ${formatTime(changed_at)}`)
              .join(", "),
          );
          run.check(
            "The event was published and the search is finished",
            !!event?.published_at && !!search?.finished_at,
            `Published after ${countOf(event?.attempts ?? 0, "attempt")}, ${countOf(search?.offer_rounds ?? 0, "round")} of offers.`,
          );
          const ready = history.find(({ status }) => status === "READY")!.changed_at;
          const first = trace.offers[0]!.offered_at;
          run.note(
            "From READY to the first offer",
            formatMilliseconds(Date.parse(first) - Date.parse(ready)),
          );
        },
      },
      {
        title: "Verify that the rider is free again",
        limitSeconds: 15,
        work: (run) => checkLoad(run, rider, 0),
      },
    ];
  },
};
