import { getOrderTrace } from "@/api/operations";
import { acceptRiderOffer } from "@/api/riders";
import {
  acceptAs,
  bringRiders,
  checkAssignment,
  deliver,
  distanceToRestaurant,
  findRider,
  formatDistance,
  OFFER_LIMIT_SECONDS,
  placesAround,
  placesNearby,
  prepareReadyOrder,
  waitForOffers,
} from "@/features/scenarios/blocks";
import { checkPreconditions } from "@/features/scenarios/preconditions";
import type { ScenarioDefinition } from "@/features/scenarios/scenario";
import { formatMilliseconds, formatTime } from "@/lib/format";
import type { Order } from "@/types/api";
import type { OfferTrace } from "@/types/operations";

/** The only rider who is asked does not answer. */
export const offerTimeout: ScenarioDefinition = {
  id: "offer-timeout",
  name: "Offer Expiration and Retry",
  concept: "Time limits, and work that continues by itself",
  description:
    "Only one rider is close enough, and does not answer. After 30 real seconds the offer expires. Then a second rider comes closer, and the search asks them without anybody pressing a button.",
  expectedSeconds: 40,
  maximumSeconds: 180,
  preconditions: ["workers", "free-riders", "time"],
  afterCancelling:
    "The order stays READY, and the dispatch worker keeps looking for a rider for it.",
  lesson: [
    "Whoever asks a person must plan for silence. So every offer has an end, and it is stored in the database together with the offer. No program has to stay awake and count: if the worker restarts in the meantime, the end is still there.",
    "The rider’s phone only shows the countdown. Whether an offer is still valid is decided by the backend, with the clock of the database, and also when the phone sends its answer a moment too late.",
    "After the end, the worker searches again. Riders who were asked a moment ago get a break of 30 seconds, and those who were never asked come first.",
  ],
  hasMap: true,
  createSteps: () => {
    let order: Order;
    let offer: OfferTrace;
    return [
      checkPreconditions(),
      {
        title: "Leave only one rider inside the search radius",
        limitSeconds: 30,
        work: async (run) => {
          const { radiusKm } = run.area;
          const fleet = await bringRiders(
            run,
            placesAround(run, [0.13, 1 + 1 / radiusKm, 1 + 2 / radiusKm]),
          );
          const [near, ...far] = run.riders.map((rider) =>
            distanceToRestaurant(run, findRider(fleet, rider)),
          );
          run.check(
            "One rider is inside the radius, and two are outside",
            near! < radiusKm * 1000 && far.every((meters) => meters > radiusKm * 1000),
            `The radius is ${radiusKm} km. Straight distances: ${[near!, ...far]
              .map(formatDistance)
              .join(", ")}.`,
          );
        },
      },
      {
        title: "Prepare an order until it is READY",
        limitSeconds: 30,
        work: async (run) => {
          order = await prepareReadyOrder(run);
        },
      },
      {
        title: "Wait for the first offer",
        limitSeconds: OFFER_LIMIT_SECONDS,
        work: async (run) => {
          const offers = await waitForOffers(run, order.id);
          offer = offers[0]!;
          run.check(
            "Only the rider inside the radius was asked",
            offers.length === 1 && offer.rider_id === run.riders[0].id,
            `${offers.length} offer, to ${run.riders[0].name}.`,
          );
        },
      },
      {
        title: "Nobody answers until the offer expires",
        limitSeconds: 60,
        work: async (run) => {
          const end = Date.parse(offer.expires_at);
          const trace = await run.until({
            label: "The rider does not answer. The offer is open for",
            endsAt: end,
            read: () => getOrderTrace(run.sessionId, order.id, run.signal),
            isDone: ({ offers }) =>
              offers.some(({ id, status }) => id === offer.id && status === "EXPIRED"),
            describe: () => "The offer is still open.",
          });
          run.check(
            "The backend has closed the offer as expired",
            trace.order.rider_id === null,
            `Offered at ${formatTime(offer.offered_at)}, expired at ${formatTime(offer.expires_at)}, no rider assigned.`,
          );
          run.note(
            "Lifetime of the offer",
            formatMilliseconds(end - Date.parse(offer.offered_at)),
          );
          const rider = run.riders[0];
          await run.expectRefusal("An answer that comes too late is refused", 409, () =>
            acceptRiderOffer(rider.client, rider.id, offer.id),
          );
        },
      },
      {
        title: "A second rider comes close",
        limitSeconds: 30,
        work: async (run) => {
          const [, , outside] = placesAround(run, [0, 0, 1 + 2 / run.area.radiusKm]);
          const [near, second] = placesNearby(run);
          await bringRiders(run, [near!, second!, outside!]);
        },
      },
      {
        title: "The search asks the new rider by itself",
        limitSeconds: OFFER_LIMIT_SECONDS,
        work: async (run) => {
          const [next] = await waitForOffers(run, order.id, [offer]);
          const { search } = await getOrderTrace(run.sessionId, order.id, run.signal);
          run.check(
            "It is a new round, with the rider who was never asked",
            next!.rider_id === run.riders[1].id && (search?.offer_rounds ?? 0) >= 2,
            `Round ${search?.offer_rounds ?? 0}, offer to ${run.riders[1].name}.`,
          );
        },
      },
      {
        title: "The second rider accepts",
        limitSeconds: 20,
        work: async (run) => {
          await acceptAs(run, run.riders[1], order.id);
          await checkAssignment(run, order.id, run.riders[1]);
        },
      },
      {
        title: "Deliver the order, so that all riders are free again",
        limitSeconds: 20,
        work: (run) => deliver(run, run.riders[1], order.id),
      },
    ];
  },
};
