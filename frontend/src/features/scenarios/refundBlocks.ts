import { getOrderTrace } from "@/api/operations";
import { getOrder } from "@/api/orders";
import { countOf } from "@/features/operations/operationsTexts";
import type { ScenarioRun } from "@/features/scenarios/ScenarioRun";
import { formatMoney, formatTime, shortId } from "@/lib/format";
import type { CancellationReason, Order } from "@/types/api";

/*
 * Building blocks for the scenarios about cancelled orders. They read what the backend has stored
 * about the money, and never decide anything themselves.
 */

/**
 * Time limit until a refund is done. Normally it takes about a second. If the payment system does
 * not answer, the worker tries again after 2, 4, 8 and more seconds.
 */
export const REFUND_LIMIT_SECONDS = 60;

/** Seconds that a restaurant has to accept an order, from the two times that the backend stores. */
export function acceptanceSeconds({ paid_at, acceptance_deadline }: Order): number {
  if (!paid_at || !acceptance_deadline) return NaN;
  return (Date.parse(acceptance_deadline) - Date.parse(paid_at)) / 1000;
}

/** Checks that an order is cancelled, for the expected reason. */
export function checkCancelled(
  run: ScenarioRun,
  order: Order,
  reason: CancellationReason,
) {
  run.check(
    "The backend has cancelled the order",
    order.status === "CANCELLED" && order.cancellation_reason === reason,
    `Order ${shortId(order.id)} is ${order.status}, reason ${order.cancellation_reason}.`,
  );
}

/**
 * Waits until the money is back. The customer asks, and only what the backend has stored counts.
 *
 * @returns The order after the refund.
 */
export async function waitForRefund(
  run: ScenarioRun,
  orderId: string,
  customer = run.customer,
): Promise<Order> {
  const order = await run.until({
    label: "Waiting for the refund worker",
    read: () => getOrder(customer.client, orderId, run.signal),
    // After REFUND_FAILED, waiting would be pointless. The check below then fails.
    isDone: ({ payment_status }) => payment_status !== "REFUND_PENDING",
    describe: ({ payment_status }) => `The payment is ${payment_status}.`,
    everyMs: 500,
  });
  run.check(
    "The customer has the money back",
    order.payment_status === "REFUNDED" && order.refunded_at !== null,
    `Order ${shortId(orderId)}: ${formatMoney(order.total)}, payment ${order.payment_status}${
      order.refunded_at ? ` since ${formatTime(order.refunded_at)}` : ""
    }.`,
  );
  return order;
}

/** Checks in the database that an order has exactly one refund, with the full amount. */
export async function checkSingleRefund(run: ScenarioRun, order: Order) {
  const { refund } = await getOrderTrace(run.sessionId, order.id, run.signal);
  const steps = refund?.steps ?? [];
  /** Counts the steps of one kind. */
  const count = (wanted: string) => steps.filter(({ type }) => type === wanted).length;
  run.check(
    "Exactly one refund was requested, and exactly one was successful",
    count("REQUESTED") === 1 && count("SUCCEEDED") === 1,
    `Steps of order ${shortId(order.id)}: ${steps.map(({ type }) => type).join(", ") || "none"}.`,
  );
  run.check(
    "The refund has the amount of the payment",
    refund?.amount === order.total,
    `Paid ${formatMoney(order.total)}, refunded ${formatMoney(refund?.amount ?? 0)}.`,
  );
}

/** Checks that dispatch has never heard of an order: no event, no search, no offer, no rider. */
export async function checkNeverDispatched(run: ScenarioRun, orderId: string) {
  const trace = await getOrderTrace(run.sessionId, orderId, run.signal);
  const { order, event, search, offers } = trace;
  run.check(
    "No rider was asked, and none has the order",
    !event && !search && offers.length === 0 && order.rider_id === null,
    `Order ${shortId(orderId)}: ${event ? "an" : "no"} event, ${search ? "a" : "no"} search, ${countOf(offers.length, "offer")}, ${order.rider_id ? "a" : "no"} rider.`,
  );
}
