import { ApiError } from "@/api/errors";
import { acceptRiderOffer } from "@/api/riders";
import {
  bringRiders,
  checkAssignment,
  checkLoad,
  deliver,
  isRefusal,
  OFFER_LIMIT_SECONDS,
  placesNearby,
  prepareReadyOrder,
  waitForOffers,
} from "@/features/scenarios/blocks";
import { checkPreconditions } from "@/features/scenarios/preconditions";
import type { ScenarioDefinition } from "@/features/scenarios/scenario";
import {
  ScenarioError,
  type ScenarioRider,
  type ScenarioRun,
} from "@/features/scenarios/ScenarioRun";
import { formatMilliseconds, formatTime } from "@/lib/format";
import type { Order } from "@/types/api";
import type { OfferTrace } from "@/types/operations";

/** What became of the request of one rider. */
interface Attempt {
  rider: ScenarioRider;
  offerId: string;
  hasWon: boolean;
  startedAt: number;
  finishedAt: number;
}

/** Sends the acceptance of one rider, and writes down what they were told. */
async function tryToAccept(
  run: ScenarioRun,
  rider: ScenarioRider,
  offerId: string,
): Promise<Attempt> {
  const startedAt = performance.now();
  /** Describes the attempt after its answer has arrived. */
  const end = (hasWon: boolean, answer: string): Attempt => {
    run.note(rider.name, answer);
    return { rider, offerId, hasWon, startedAt, finishedAt: performance.now() };
  };
  try {
    await acceptRiderOffer(rider.client, rider.id, offerId);
    return end(true, "HTTP 200: got the order");
  } catch (error) {
    // Anything else than a clear "no" is not an answer to our question.
    if (!isRefusal(error, 409)) throw error;
    return end(false, `HTTP 409: ${error.message}`);
  }
}

/** Three riders accept the same order at the same moment. */
export const concurrentAcceptance: ScenarioDefinition = {
  id: "concurrent-acceptance",
  name: "Three Riders, One Order",
  concept: "Race conditions, row locks and transactions",
  description:
    "All three riders get an offer for the same order and accept it at the same moment. Exactly one of them may win, and the two others must get a clear answer.",
  expectedSeconds: 5,
  maximumSeconds: 120,
  preconditions: ["workers", "free-riders", "time"],
  afterCancelling:
    "The order may still be looking for a rider, or one of the riders may have it.",
  lesson: [
    "A race condition is a mistake that happens only when two things happen at the same moment. Imagine two people who look at the last free seat, see that it is empty, and both sit down. Each of them was right when they looked.",
    "The backend prevents it with a row lock in PostgreSQL. Whoever wants the order must first lock its row, like taking the only key to a room. The other two requests wait outside. When they get the key, they read again, see that the order has a rider, and are refused with HTTP 409.",
    "Everything that belongs to an acceptance happens in one transaction: the winner’s offer, the rider of the order, and the end of all other offers. Either all of it is stored or nothing, so nobody can ever see half of it.",
  ],
  createSteps: () => {
    let order: Order;
    let offers: OfferTrace[];
    let attempts: Attempt[];
    let winner: ScenarioRider;
    return [
      checkPreconditions(),
      {
        title: "Bring all three riders online near the restaurant",
        limitSeconds: 30,
        work: async (run) => {
          await bringRiders(run, placesNearby(run));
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
        title: "Wait until all three riders are asked at the same time",
        limitSeconds: OFFER_LIMIT_SECONDS,
        work: async (run) => {
          offers = await waitForOffers(run, order.id);
          run.check(
            "Every rider has an open offer for the same order",
            offers.length === 3,
            offers.length === 3
              ? `Three offers, valid until ${formatTime(offers[0]!.expires_at)}.`
              : `This server asks only ${offers.length} at once. Set DISPATCH_OFFER_BATCH_SIZE=3 for this scenario.`,
          );
        },
      },
      {
        title: "All three accept at the same moment",
        limitSeconds: 20,
        work: async (run) => {
          // All requests are sent before the first answer arrives. `allSettled` waits for all of
          // them, whether they succeed or not. `all` would give up after the first refusal.
          const results = await Promise.allSettled(
            run.riders.map((rider) =>
              tryToAccept(
                run,
                rider,
                offers.find(({ rider_id }) => rider_id === rider.id)!.id,
              ),
            ),
          );
          attempts = results.map((result) => {
            if (result.status === "fulfilled") return result.value;
            const { reason } = result as { reason: unknown };
            throw reason instanceof ApiError
              ? reason
              : new ScenarioError("A request ended without an answer.");
          });
          const lastStart = Math.max(...attempts.map(({ startedAt }) => startedAt));
          const firstEnd = Math.min(...attempts.map(({ finishedAt }) => finishedAt));
          run.check(
            "All three requests were on their way at the same time",
            lastStart < firstEnd,
            `The last one was sent ${formatMilliseconds(firstEnd - lastStart)} before the first answer arrived.`,
          );
        },
      },
      {
        title: "Verify that exactly one rider was successful",
        limitSeconds: 15,
        work: async (run) => {
          const winners = attempts.filter(({ hasWon }) => hasWon);
          run.check(
            "One rider got the order, and two were refused",
            winners.length === 1,
            `${winners.length} successful, ${attempts.length - winners.length} refused.`,
          );
          winner = winners[0]!.rider;
          run.note("Winner", winner.name);
          await checkAssignment(run, order.id, winner);
        },
      },
      {
        title: "The other two try again",
        limitSeconds: 15,
        work: async (run) => {
          for (const { rider, offerId } of attempts.filter(({ hasWon }) => !hasWon)) {
            await run.expectRefusal(`${rider.name} is refused again`, 409, () =>
              acceptRiderOffer(rider.client, rider.id, offerId),
            );
          }
        },
      },
      {
        title: "Verify how many orders everybody carries",
        limitSeconds: 15,
        work: async (run) => {
          for (const rider of run.riders) {
            await checkLoad(run, rider, rider === winner ? 1 : 0);
          }
        },
      },
      {
        title: "Deliver the order, so that all riders are free again",
        limitSeconds: 20,
        work: (run) => deliver(run, winner, order.id),
      },
    ];
  },
};
