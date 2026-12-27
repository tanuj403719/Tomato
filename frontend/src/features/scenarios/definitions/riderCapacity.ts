import {
  acceptAs,
  bringRiders,
  checkAssignment,
  checkLoad,
  deliver,
  nameRiders,
  OFFER_LIMIT_SECONDS,
  placesNearby,
  prepareReadyOrder,
  waitForOffers,
} from "@/features/scenarios/blocks";
import { checkPreconditions } from "@/features/scenarios/preconditions";
import type { ScenarioDefinition } from "@/features/scenarios/scenario";
import type { ScenarioRider, ScenarioRun } from "@/features/scenarios/ScenarioRun";
import { shortId } from "@/lib/format";

/** How an order that this run has placed is to be delivered in the end. */
interface Delivery {
  orderId: string;
  rider: ScenarioRider;
}

/** Prepares an order, and returns it with the riders who were asked. */
async function offerNewOrder(run: ScenarioRun) {
  const { id } = await prepareReadyOrder(run);
  const offers = await waitForOffers(run, id);
  return { id, asked: offers.map(({ rider_id }) => rider_id) };
}

/** A rider takes three orders, and does not get a fourth one until they have delivered one. */
export const riderCapacity: ScenarioDefinition = {
  id: "rider-capacity",
  name: "Rider Capacity Enforcement",
  concept: "A limit that also holds under pressure",
  description:
    "One rider accepts three orders and is full. The fourth order goes to somebody else. After one delivery, the first rider is asked again.",
  expectedSeconds: 10,
  maximumSeconds: 180,
  preconditions: ["workers", "free-riders", "time"],
  afterCancelling:
    "Orders that a rider has already accepted stay with that rider. You can finish them in the rider portal.",
  lesson: [
    "A rider may carry at most three orders at once. The backend checks that twice: the dispatch worker does not even ask a full rider, and the acceptance counts again.",
    "The second check looks unnecessary, but it is the important one. A rider can have offers for two orders and only one free place, and tap on both. So the backend first locks the row of the rider and then counts. Two acceptances of the same rider can therefore never count at the same moment.",
    "The number is not stored anywhere. It is counted from the orders themselves, so it can never get out of step with them. A delivered order simply no longer counts.",
  ],
  createSteps: () => {
    const open: Delivery[] = [];
    let busy: ScenarioRider;
    return [
      checkPreconditions(),
      {
        title: "Bring all three riders online near the restaurant",
        limitSeconds: 30,
        work: async (run) => {
          await bringRiders(run, placesNearby(run));
          busy = run.riders[0];
          await checkLoad(run, busy, 0);
        },
      },
      ...[1, 2, 3].map((number) => ({
        title: `The same rider takes order ${number} of 3`,
        limitSeconds: OFFER_LIMIT_SECONDS + 15,
        work: async (run: ScenarioRun) => {
          const { id } = await offerNewOrder(run);
          await acceptAs(run, busy, id);
          open.push({ orderId: id, rider: busy });
        },
      })),
      {
        title: "Verify that the rider is full",
        limitSeconds: 15,
        work: (run) => checkLoad(run, busy, 3),
      },
      {
        title: "A fourth order goes to somebody else",
        limitSeconds: OFFER_LIMIT_SECONDS + 15,
        work: async (run) => {
          const { id, asked } = await offerNewOrder(run);
          run.check(
            `${busy.name} is not asked, although they are the nearest`,
            !asked.includes(busy.id),
            `Asked for order ${shortId(id)}: ${nameRiders(run, asked)}.`,
          );
          const other = run.riders.find((rider) => rider.id === asked[0])!;
          await acceptAs(run, other, id);
          await checkAssignment(run, id, other);
          open.push({ orderId: id, rider: other });
        },
      },
      {
        title: "The full rider completes one delivery",
        limitSeconds: 20,
        work: async (run) => {
          const { orderId } = open.shift()!;
          await deliver(run, busy, orderId);
          await checkLoad(run, busy, 2);
        },
      },
      {
        title: "A fifth order: the rider is asked again",
        limitSeconds: OFFER_LIMIT_SECONDS + 15,
        work: async (run) => {
          const { id, asked } = await offerNewOrder(run);
          run.check(
            `${busy.name} is asked again`,
            asked.includes(busy.id),
            `Asked for order ${shortId(id)}: ${nameRiders(run, asked)}.`,
          );
          await acceptAs(run, busy, id);
          open.push({ orderId: id, rider: busy });
          await checkLoad(run, busy, 3);
        },
      },
      {
        title: "Deliver everything, so that all riders are free again",
        limitSeconds: 40,
        work: async (run) => {
          for (const { rider, orderId } of open) await deliver(run, rider, orderId);
          for (const rider of run.riders) await checkLoad(run, rider, 0);
        },
      },
    ];
  },
};
