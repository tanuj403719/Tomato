import { getOrderTrace } from "@/api/operations";
import { getOrder, updateOrderStatus } from "@/api/orders";
import { isRefusal, payOrder, placeNewOrder } from "@/features/scenarios/blocks";
import { checkPreconditions } from "@/features/scenarios/preconditions";
import {
  acceptanceSeconds,
  checkNeverDispatched,
  checkSingleRefund,
  REFUND_LIMIT_SECONDS,
  waitForRefund,
} from "@/features/scenarios/refundBlocks";
import type { ScenarioDefinition } from "@/features/scenarios/scenario";
import { formatMilliseconds, formatTime, shortId } from "@/lib/format";
import type { Order } from "@/types/api";

/** The first order is accepted this long before its deadline. */
const EARLY_MS = 4_000;
/** The third one is tried this long after its deadline. More than any clock could be wrong. */
const LATE_MS = 1_500;
/** Longest time for the restaurant with which this scenario still works. */
const LONGEST_WAIT_SECONDS = 180;

/** Three orders, accepted shortly before, exactly at, and shortly after the deadline. */
export const nearTimeout: ScenarioDefinition = {
  id: "near-timeout",
  name: "Restaurant Acceptance Near Timeout",
  concept: "A clear boundary, and row locks when two sides act at once",
  description:
    "Three paid orders wait for the same restaurant. It accepts the first one seconds before the deadline, the second one exactly at the deadline, and the third one too late. No order may ever be both accepted and cancelled.",
  expectedSeconds: 125,
  maximumSeconds: 300,
  preconditions: ["workers", "time"],
  afterCancelling:
    "Orders that were not accepted yet are cancelled and refunded after their deadline, without this page.",
  lesson: [
    "At the deadline, two sides want to change the same order: the restaurant accepts it, and the worker cancels it. Both first have to lock the row of the order in PostgreSQL. Whoever comes second waits, then reads the order again and sees that it is decided already.",
    "There is also a clear rule for the moment itself. The backend accepts only before the deadline, and the worker cancels only from the deadline on. Both ask the clock of the database, so there is no gap and no overlap, even if the clocks of two computers differ.",
    "For the second order, both results are right. The network decides which request arrives first. What matters is that there is only one result, and that the money fits to it: accepted and paid, or cancelled and refunded.",
    "Orders that were accepted stay in the kitchen. You can mark them as ready in the restaurant portal and deliver them.",
  ],
  createSteps: () => {
    let early: Order;
    let atDeadline: Order;
    let late: Order;
    /** Whether the backend has said "yes" to the restaurant, for each order. */
    const answers = new Map<string, boolean>();
    /** Reads the deadline as a number. */
    const deadlineOf = (order: Order) => Date.parse(order.acceptance_deadline!);
    return [
      checkPreconditions(),
      {
        title: "The customer places and pays three orders",
        limitSeconds: 30,
        work: async (run) => {
          const placed = await Promise.all([1, 2, 3].map(() => placeNewOrder(run)));
          const [first, second, third] = await Promise.all(
            placed.map(({ id }) => payOrder(run, id)),
          );
          [early, atDeadline, late] = [first!, second!, third!];
          const seconds = acceptanceSeconds(early);
          run.note("Time for the restaurant", `${seconds} s`);
          run.check(
            "The time is long enough to act before its end, and short enough to wait for it",
            seconds * 1000 > EARLY_MS && seconds <= LONGEST_WAIT_SECONDS,
            `${seconds} s for each order.`,
          );
        },
      },
      {
        title: "The restaurant accepts the first one shortly before the deadline",
        limitSeconds: LONGEST_WAIT_SECONDS + 15,
        work: async (run) => {
          await run.waitUntil(
            "The restaurant hesitates. It decides in",
            deadlineOf(early) - EARLY_MS,
          );
          const order = await updateOrderStatus(
            run.restaurant.client,
            early.id,
            "ACCEPTED",
          );
          const left = deadlineOf(early) - Date.parse(order.updated_at);
          answers.set(early.id, true);
          run.note(`Order ${shortId(early.id)}`, "accepted in time");
          run.check(
            "In time is in time, however close it is",
            order.status === "ACCEPTED" && left > 0,
            `Order ${shortId(early.id)} was accepted ${formatMilliseconds(left)} before its deadline.`,
          );
        },
      },
      {
        title: "It accepts the second one exactly at the deadline",
        limitSeconds: 30,
        work: async (run) => {
          await run.waitUntil("The time of the order ends in", deadlineOf(atDeadline));
          let answer: string;
          let status: string;
          try {
            const order = await updateOrderStatus(
              run.restaurant.client,
              atDeadline.id,
              "ACCEPTED",
            );
            answers.set(atDeadline.id, true);
            status = order.status;
            answer = "HTTP 200: the restaurant was faster";
          } catch (error) {
            if (!isRefusal(error, 409)) throw error;
            answers.set(atDeadline.id, false);
            status = "refused";
            answer = `HTTP 409: ${error.message}`;
          }
          run.note(`Order ${shortId(atDeadline.id)}`, answer);
          run.check(
            "The backend gives a clear answer, yes or no",
            status === "ACCEPTED" || status === "refused",
            `${answer}. The deadline was ${formatTime(atDeadline.acceptance_deadline!)}.`,
          );
        },
      },
      {
        title: "It tries to accept the third one too late",
        limitSeconds: 30,
        work: async (run) => {
          await run.waitUntil("One moment longer", deadlineOf(late) + LATE_MS);
          await run.expectRefusal("Too late is too late", 409, () =>
            updateOrderStatus(run.restaurant.client, late.id, "ACCEPTED"),
          );
          answers.set(late.id, false);
          run.note(`Order ${shortId(late.id)}`, "refused, too late");
        },
      },
      {
        title: "Verify that no order is both accepted and cancelled",
        limitSeconds: 60,
        work: async (run) => {
          for (const { id } of [early, atDeadline, late]) {
            // The worker cancels within a second, but not in the very moment of the deadline.
            const { status } = await run.until({
              label: `Waiting until order ${shortId(id)} is decided`,
              read: () => getOrder(run.customer.client, id, run.signal),
              isDone: (order) => order.status !== "PLACED",
              describe: (order) => `It is ${order.status}.`,
              everyMs: 500,
            });
            const { history } = await getOrderTrace(run.sessionId, id, run.signal);
            const steps = history.map((step) => step.status);
            const wasAccepted = steps.includes("ACCEPTED");
            run.check(
              `Order ${shortId(id)} has exactly one of the two results`,
              wasAccepted !== steps.includes("CANCELLED") &&
                wasAccepted === answers.get(id) &&
                status === (wasAccepted ? "ACCEPTED" : "CANCELLED"),
              `Its whole history: ${steps.join(", ")}.`,
            );
          }
        },
      },
      {
        title: "Verify that the money fits to the result",
        limitSeconds: 2 * REFUND_LIMIT_SECONDS,
        work: async (run) => {
          for (const order of [early, atDeadline, late]) {
            if (!answers.get(order.id)) {
              await checkSingleRefund(run, await waitForRefund(run, order.id));
              continue;
            }
            const { order: now, refund } = await getOrderTrace(
              run.sessionId,
              order.id,
              run.signal,
            );
            run.check(
              "An accepted order stays paid, and has no refund",
              now.payment_status === "SUCCEEDED" && refund === null,
              `Order ${shortId(order.id)}: payment ${now.payment_status}.`,
            );
          }
        },
      },
      {
        title: "Verify that dispatch was not started for any of them",
        limitSeconds: 15,
        work: async (run) => {
          // Accepted food is not ready yet, and cancelled food will never be.
          for (const { id } of [early, atDeadline, late]) {
            await checkNeverDispatched(run, id);
          }
        },
      },
    ];
  },
};
