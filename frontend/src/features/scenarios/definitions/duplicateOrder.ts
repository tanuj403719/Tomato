import { listOrders, placeOrder, type PlacedOrder } from "@/api/orders";
import { createOrderBody } from "@/features/scenarios/blocks";
import { checkPreconditions } from "@/features/scenarios/preconditions";
import type { ScenarioDefinition } from "@/features/scenarios/scenario";
import { createUuid } from "@/lib/uuid";
import type { NewOrder } from "@/types/api";

/** How many copies are sent at the same moment. */
const COPIES = 5;

/** An order is sent several times, as after a double click or a lost answer. */
export const duplicateOrder: ScenarioDefinition = {
  id: "duplicate-order",
  name: "Duplicate Order Protection",
  concept: "Idempotency: doing it twice is like doing it once",
  description:
    "The same order arrives several times, as after a double click or a bad connection. The backend creates it once, and refuses a different order that uses the same key.",
  expectedSeconds: 2,
  maximumSeconds: 60,
  preconditions: ["time"],
  afterCancelling:
    "Up to two unpaid orders remain. They do no harm: dispatch never sees an order before it is paid and cooked.",
  lesson: [
    "Imagine you press “Order” and the answer gets lost on its way back. Has the order arrived? Your phone cannot know, so it has to ask again, and nobody wants to get two pizzas.",
    "So the phone invents a random number, the idempotency key, and sends the same one with every attempt. The database has a rule that a customer’s key exists only once. The first request creates the order, and every copy gets the same order back.",
    "This also works when the copies arrive at the same moment. Asking “does it exist?” and then creating it would not be enough, because two requests could both hear “no”. The unique rule of the database decides, and it cannot be overtaken.",
    "The two orders of this run stay unpaid. That is on purpose: they show that nothing was deleted to make the numbers fit.",
  ],
  createSteps: () => {
    const keys = [createUuid(), createUuid()] as const;
    let bodies: readonly [NewOrder, NewOrder];
    let original: PlacedOrder;
    let copies: PlacedOrder[];
    return [
      checkPreconditions(),
      {
        title: "Send an order with a new key",
        limitSeconds: 15,
        work: async (run) => {
          const body = createOrderBody(run);
          // Different addresses, so that both orders can be counted afterwards.
          bodies = [
            { ...body, delivery_address: `${body.delivery_address}, key ${keys[0]}` },
            { ...body, delivery_address: `${body.delivery_address}, key ${keys[1]}` },
          ];
          original = await placeOrder(run.customer.client, bodies[0], keys[0]);
          run.addOrder(original.order.id);
          run.note("Idempotency key", keys[0]);
          run.note("Order of the first request", original.order.id);
          run.check(
            "The backend has created an order",
            original.status === 201,
            `HTTP ${original.status}, which means “created”.`,
          );
        },
      },
      {
        title: "Send exactly the same request again",
        limitSeconds: 15,
        work: async (run) => {
          const copy = await placeOrder(run.customer.client, bodies[0], keys[0]);
          run.note("Order of the second request", copy.order.id);
          run.check(
            "It is the same order and not a new one",
            copy.order.id === original.order.id && copy.status === 200,
            `HTTP ${copy.status} instead of 201, with the same order ID.`,
          );
        },
      },
      {
        title: `Send ${COPIES} copies of another order at the same moment`,
        limitSeconds: 20,
        work: async (run) => {
          copies = await Promise.all(
            Array.from({ length: COPIES }, () =>
              placeOrder(run.customer.client, bodies[1], keys[1]),
            ),
          );
          const ids = new Set(copies.map(({ order }) => order.id));
          const created = copies.filter(({ status }) => status === 201).length;
          run.addOrder(copies[0]!.order.id);
          run.note("Second key", keys[1]);
          run.note("Order of all copies", [...ids].join(", "));
          run.check(
            "One copy has created the order, and all others got the same one",
            ids.size === 1 && created === 1,
            `Answers: ${copies.map(({ status }) => status).join(", ")}. Different order IDs: ${ids.size}.`,
          );
        },
      },
      {
        title: "Send a different order with the first key",
        limitSeconds: 15,
        work: (run) =>
          run.expectRefusal("The backend refuses the conflict", 409, () =>
            placeOrder(run.customer.client, { ...bodies[0], total: 1 }, keys[0]),
          ),
      },
      {
        title: "Count the orders in the database",
        limitSeconds: 15,
        work: async (run) => {
          const { orders } = await listOrders(run.customer.client, {
            statuses: [],
            cursor: null,
            limit: 50,
          });
          const counts = bodies.map(
            ({ delivery_address }) =>
              orders.filter((order) => order.delivery_address === delivery_address)
                .length,
          );
          const sent = 1 + 1 + COPIES + 1;
          run.note("Requests sent", String(sent));
          run.note("Orders stored", String(counts[0]! + counts[1]!));
          run.check(
            "There is exactly one order for each key",
            counts.every((count) => count === 1),
            `${counts[0]} for the first key and ${counts[1]} for the second one, after ${sent} requests.`,
          );
          run.check(
            "The refused request has changed nothing",
            orders.find(({ id }) => id === original.order.id)?.total ===
              original.order.total,
            `The first order still costs ${original.order.total}.`,
          );
        },
      },
    ];
  },
};
