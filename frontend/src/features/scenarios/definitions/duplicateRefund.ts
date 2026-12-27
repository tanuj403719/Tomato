import { simulatePayment } from "@/api/demo";
import { listActivity } from "@/api/operations";
import { rejectOrder } from "@/api/orders";
import { payOrder, placeNewOrder } from "@/features/scenarios/blocks";
import { checkPreconditions } from "@/features/scenarios/preconditions";
import {
  checkCancelled,
  checkNeverDispatched,
  checkSingleRefund,
  REFUND_LIMIT_SECONDS,
  waitForRefund,
} from "@/features/scenarios/refundBlocks";
import type { ScenarioDefinition } from "@/features/scenarios/scenario";
import type { Order, RejectionReason } from "@/types/api";

/** The reasons of the requests that are sent at the same moment. One request for each of them. */
const REASONS: RejectionReason[] = [
  "ITEM_UNAVAILABLE",
  "KITCHEN_TOO_BUSY",
  "RESTAURANT_CLOSED",
  "TECHNICAL_PROBLEM",
  "ITEM_UNAVAILABLE",
];
/** Time in which a second refund would have shown up. A refund usually takes about a second. */
const WATCH_MS = 4_000;

/** The same order is rejected several times, during and after the refund. */
export const duplicateRefund: ScenarioDefinition = {
  id: "duplicate-refund",
  name: "Duplicate Refund Protection",
  concept: "Idempotency for money that goes back",
  description:
    "The restaurant rejects the same order five times at the same moment, and once more after the refund. The payment message is repeated as well. The customer must get the money back exactly once.",
  expectedSeconds: 7,
  maximumSeconds: 120,
  preconditions: ["workers", "time"],
  afterCancelling:
    "The order may still wait for its restaurant. If it was rejected already, the backend finishes the refund by itself.",
  lesson: [
    "Giving money back twice is as bad as not giving it back at all. So there is not one protection but three, one behind the other.",
    "First, whoever cancels an order must lock its row. The second request waits, then sees that the order is cancelled already, and only gets told the result. Second, the database allows only one refund for each order. That is a unique rule, and no program can get around it.",
    "Third, a worker could crash after the payment system has sent the money, but before it could write that down. Then the refund is tried again. That is why the ID of the refund is sent along every time: the payment system recognises it, and answers “I have already done that” instead of paying twice.",
  ],
  createSteps: () => {
    let order: Order;
    return [
      checkPreconditions(),
      {
        title: "The customer places an order and pays",
        limitSeconds: 20,
        work: async (run) => {
          const { id } = await placeNewOrder(run);
          order = await payOrder(run, id);
        },
      },
      {
        title: `Reject the order ${REASONS.length} times at the same moment`,
        limitSeconds: 20,
        work: async (run) => {
          const results = await Promise.all(
            REASONS.map((reason) => rejectOrder(run.restaurant.client, order.id, reason)),
          );
          order = results[0]!;
          checkCancelled(run, order, "RESTAURANT_REJECTED");
          const reasons = new Set(
            results.map(({ rejection_reason }) => rejection_reason),
          );
          const times = new Set(results.map(({ cancelled_at }) => cancelled_at));
          run.check(
            "All requests got the same answer: one cancellation, with one reason",
            reasons.size === 1 && times.size === 1,
            `${results.length} answers, ${reasons.size} different reason (${[...reasons].join(", ")}), ${times.size} different time.`,
          );
          run.note("Requests to reject", String(results.length));
        },
      },
      {
        title: "The payment message arrives again",
        limitSeconds: 15,
        work: async (run) => {
          const again = await simulatePayment(run.customer.client, order.id);
          run.check(
            "It does not bring the order back to life",
            again.status === "CANCELLED" && again.payment_status !== "SUCCEEDED",
            `The order is still ${again.status}, the payment ${again.payment_status}.`,
          );
        },
      },
      {
        title: "Wait for the refund",
        limitSeconds: REFUND_LIMIT_SECONDS,
        work: async (run) => {
          order = await waitForRefund(run, order.id);
        },
      },
      {
        title: "Reject the order once more after the refund",
        limitSeconds: 15,
        work: async (run) => {
          const again = await rejectOrder(
            run.restaurant.client,
            order.id,
            "KITCHEN_TOO_BUSY",
          );
          run.check(
            "Nothing changes any more",
            again.payment_status === "REFUNDED" &&
              again.refunded_at === order.refunded_at &&
              again.rejection_reason === order.rejection_reason,
            `Still ${again.payment_status}, with the first reason ${again.rejection_reason}.`,
          );
        },
      },
      {
        title: "Wait whether a second refund appears",
        limitSeconds: 30,
        work: async (run) => {
          await run.sleep(WATCH_MS);
          await checkSingleRefund(run, order);
          const { entries } = await listActivity(
            run.sessionId,
            { kinds: ["REFUND_REQUESTED", "REFUND_SUCCEEDED"], orderId: order.id },
            { cursor: null, limit: 50 },
            run.signal,
          );
          run.note("Refunds stored", String(entries.length / 2));
          run.check(
            "The timeline of the control center says the same",
            entries.length === 2,
            `Entries: ${entries.map(({ kind }) => kind).join(", ")}.`,
          );
        },
      },
      {
        title: "Verify that no rider was involved",
        limitSeconds: 15,
        work: (run) => checkNeverDispatched(run, order.id),
      },
    ];
  },
};
