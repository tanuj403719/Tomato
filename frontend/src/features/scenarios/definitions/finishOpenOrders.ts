import { listOperationsOrders } from "@/api/operations";
import { CARRIED_STATUSES } from "@/features/orders/orderStatus";
import {
  acceptAs,
  bringRiders,
  changeAsRider,
  placesNearby,
  waitForOffers,
} from "@/features/scenarios/blocks";
import { checkPreconditions } from "@/features/scenarios/preconditions";
import type { ScenarioDefinition } from "@/features/scenarios/scenario";
import type { ScenarioRun } from "@/features/scenarios/ScenarioRun";

/** Reads the orders that occupy a rider or are waiting for one. */
async function readOpenOrders(run: ScenarioRun) {
  const { orders } = await listOperationsOrders(
    run.sessionId,
    { statuses: CARRIED_STATUSES, dispatchStatuses: [] },
    { cursor: null, limit: 50 },
    run.signal,
  );
  return orders;
}

/**
 * Not a demonstration, but a helper: it delivers what a cancelled run has left behind, so that the
 * next scenario can start. It uses the same requests as people do. Nothing is deleted.
 */
export const finishOpenOrders: ScenarioDefinition = {
  id: "finish-open-orders",
  name: "Finish the open orders",
  concept: "Tidying up without deleting anything",
  description:
    "Finds a rider for every order that is still waiting, and delivers all orders that are on their way.",
  expectedSeconds: 10,
  maximumSeconds: 240,
  preconditions: ["workers", "time"],
  afterCancelling: "Orders that are not finished yet stay open.",
  lesson: ["All orders of your demo are delivered, and all riders are free."],
  createSteps: () => [
    checkPreconditions(),
    {
      title: "Bring all three riders online near the restaurant",
      limitSeconds: 30,
      work: async (run) => {
        await bringRiders(run, placesNearby(run));
      },
    },
    {
      title: "Deliver every open order",
      limitSeconds: 200,
      work: async (run) => {
        let orders = await readOpenOrders(run);
        // Every round finishes at least one order, or finds a rider for one.
        while (orders.length) {
          const carried = orders.flatMap((order) => {
            const rider = run.riders.find(({ id }) => id === order.rider_id);
            return rider ? [{ order, rider }] : [];
          });
          for (const { order, rider } of carried) {
            if (order.status === "READY") {
              await changeAsRider(run, rider, order.id, "PICKED_UP");
            }
            await changeAsRider(run, rider, order.id, "DELIVERED");
          }
          const waiting = orders.find(({ rider_id }) => rider_id === null);
          if (waiting) {
            const [offer] = await waitForOffers(run, waiting.id);
            await acceptAs(
              run,
              run.riders.find(({ id }) => id === offer!.rider_id)!,
              waiting.id,
            );
          }
          orders = await readOpenOrders(run);
        }
        run.check(
          "No order is open any more",
          orders.length === 0,
          `The backend lists ${orders.length}.`,
        );
      },
    },
  ],
};
