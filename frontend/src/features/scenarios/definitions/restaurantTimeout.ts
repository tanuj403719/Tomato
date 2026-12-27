import { simulatePayment } from "@/api/demo";
import { getOrder, updateOrderStatus } from "@/api/orders";
import { payOrder, placeNewOrder } from "@/features/scenarios/blocks";
import { checkPreconditions } from "@/features/scenarios/preconditions";
import {
  acceptanceSeconds,
  checkCancelled,
  checkNeverDispatched,
  checkSingleRefund,
  REFUND_LIMIT_SECONDS,
  waitForRefund,
} from "@/features/scenarios/refundBlocks";
import type { ScenarioDefinition } from "@/features/scenarios/scenario";
import { formatMilliseconds, formatTime } from "@/lib/format";
import type { Order } from "@/types/api";

/** A server can be configured with a longer time. Then this scenario refuses to wait. */
const LONGEST_WAIT_SECONDS = 180;

/** A paid order that no restaurant accepts. The real deadline passes, without any shortcut. */
export const restaurantTimeout: ScenarioDefinition = {
  id: "restaurant-timeout",
  name: "Restaurant Acceptance Timeout",
  concept: "Deadlines in the database, and the Saga pattern",
  description:
    "A customer pays, and the restaurant does not react. The scenario waits for the real deadline. Then the backend must cancel the order and give the money back, without anybody pressing a button.",
  expectedSeconds: 125,
  maximumSeconds: 280,
  preconditions: ["workers", "time"],
  afterCancelling:
    "The order keeps waiting for its restaurant. If nobody accepts it, the backend cancels it after the deadline and gives the money back.",
  lesson: [
    "A customer should not wait for ever for a restaurant that does not look at its screen. So every payment starts a clock. The end of the time is stored in PostgreSQL together with the payment, and not in the memory of a program. If the worker crashes and starts again, it simply looks which deadlines have passed.",
    "Cooking, paying and riding are different steps, and one transaction cannot cover all of them: a bank does not wait for a kitchen. The Saga pattern solves this. Every step is stored by itself, and if a later one fails, the earlier ones are compensated. Here the compensation is the refund.",
    "The cancellation and the request for the refund are stored in one transaction. So there can never be a cancelled order whose money was forgotten. A worker then carries out the request, and repeats it if the payment system does not answer.",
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
          const seconds = acceptanceSeconds(order);
          run.check(
            "The deadline of the restaurant is stored with the payment",
            seconds > 0,
            `${seconds} s after the payment, at ${formatTime(order.acceptance_deadline!)}.`,
          );
          run.note("Time for the restaurant", `${seconds} s`);
          run.note("Deadline", formatTime(order.acceptance_deadline!));
          run.check(
            `The time is short enough to wait for it`,
            seconds <= LONGEST_WAIT_SECONDS,
            `This scenario waits ${LONGEST_WAIT_SECONDS} s at most.`,
          );
        },
      },
      {
        title: "The payment arrives a second time",
        limitSeconds: 15,
        work: async (run) => {
          // Payment providers repeat their messages when they are not sure that one has arrived.
          const again = await simulatePayment(run.customer.client, order.id);
          run.check(
            "The deadline has not moved",
            again.acceptance_deadline === order.acceptance_deadline,
            `Still ${formatTime(again.acceptance_deadline!)}.`,
          );
        },
      },
      {
        title: "The restaurant does nothing until the time is over",
        limitSeconds: LONGEST_WAIT_SECONDS + 30,
        work: async (run) => {
          const deadline = Date.parse(order.acceptance_deadline!);
          order = await run.until({
            label: "The restaurant can still accept for",
            endsAt: deadline,
            read: () => getOrder(run.customer.client, order.id, run.signal),
            isDone: ({ status }) => status !== "PLACED",
            describe: ({ status, payment_status }) =>
              `The order is ${status}, the payment ${payment_status}.`,
            everyMs: 2000,
          });
          checkCancelled(run, order, "RESTAURANT_ACCEPTANCE_TIMEOUT");
          const late = Date.parse(order.cancelled_at!) - deadline;
          run.check(
            "That did not happen a moment too early",
            late >= 0,
            `Cancelled ${formatMilliseconds(late)} after the deadline, by the clock of the database.`,
          );
          run.note("Cancelled after the deadline by", formatMilliseconds(late));
        },
      },
      {
        title: "The restaurant tries to accept it now",
        limitSeconds: 15,
        work: (run) =>
          run.expectRefusal("The backend refuses, because it is too late", 409, () =>
            updateOrderStatus(run.restaurant.client, order.id, "ACCEPTED"),
          ),
      },
      {
        title: "Wait for the refund",
        limitSeconds: REFUND_LIMIT_SECONDS,
        work: async (run) => {
          order = await waitForRefund(run, order.id);
          run.note(
            "From the cancellation to the refund",
            formatMilliseconds(
              Date.parse(order.refunded_at!) - Date.parse(order.cancelled_at!),
            ),
          );
        },
      },
      {
        title: "Verify that there is exactly one refund",
        limitSeconds: 15,
        work: (run) => checkSingleRefund(run, order),
      },
      {
        title: "Verify that no rider was involved",
        limitSeconds: 15,
        work: (run) => checkNeverDispatched(run, order.id),
      },
    ];
  },
};
