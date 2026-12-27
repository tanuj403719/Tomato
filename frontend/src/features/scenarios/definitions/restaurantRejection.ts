import { listOrders, rejectOrder, updateOrderStatus } from "@/api/orders";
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
import { shortId } from "@/lib/format";
import type { Order } from "@/types/api";

/** A restaurant does not want a paid order. */
export const restaurantRejection: ScenarioDefinition = {
  id: "restaurant-rejection",
  name: "Restaurant Rejection and Refund",
  concept: "Compensation: undoing a step that is already done",
  description:
    "A customer pays, and the restaurant rejects the order because an item is not available. The order must be cancelled, and the customer must get the money back exactly once.",
  expectedSeconds: 3,
  maximumSeconds: 120,
  preconditions: ["workers", "time"],
  afterCancelling:
    "The order may still wait for its restaurant. If it was rejected already, the backend finishes the refund by itself.",
  lesson: [
    "The payment was successful and stays in the history. A refund does not delete it. It is a second step with its own record, like a shop that gives you your money back and keeps both receipts.",
    "The button of the restaurant does not send any money. It only stores three things in one transaction: the order is cancelled, the reason, and the request for a refund. That takes a few milliseconds, and works even if the payment system is down at this moment. A worker does the rest.",
    "Only the restaurant of the order can reject it, and only before it has accepted. The backend checks both with every request, whatever the page shows.",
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
        title: "Another restaurant tries to reject it",
        limitSeconds: 15,
        work: (run) => {
          const other = run.restaurants[1]!;
          return run.expectRefusal(`${other.name} is refused`, 403, () =>
            rejectOrder(other.client, order.id, "KITCHEN_TOO_BUSY"),
          );
        },
      },
      {
        title: "The restaurant of the order rejects it",
        limitSeconds: 15,
        work: async (run) => {
          order = await rejectOrder(run.restaurant.client, order.id, "ITEM_UNAVAILABLE");
          checkCancelled(run, order, "RESTAURANT_REJECTED");
          run.check(
            "The reason is stored for the customer",
            order.rejection_reason === "ITEM_UNAVAILABLE",
            `Reason: ${order.rejection_reason}.`,
          );
        },
      },
      {
        title: "The restaurant changes its mind and tries to accept",
        limitSeconds: 15,
        work: (run) =>
          run.expectRefusal("A cancelled order cannot be accepted", 409, () =>
            updateOrderStatus(run.restaurant.client, order.id, "ACCEPTED"),
          ),
      },
      {
        title: "Wait for the refund",
        limitSeconds: REFUND_LIMIT_SECONDS,
        work: async (run) => {
          order = await waitForRefund(run, order.id);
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
      {
        title: "Verify what the customer sees",
        limitSeconds: 15,
        work: async (run) => {
          const { orders } = await listOrders(run.customer.client, {
            statuses: ["CANCELLED"],
            cursor: null,
            limit: 50,
          });
          const own = orders.find(({ id }) => id === order.id);
          run.check(
            "The order is in the history, with the reason and the refund",
            own?.payment_status === "REFUNDED" &&
              own.rejection_reason === "ITEM_UNAVAILABLE",
            `Order ${shortId(order.id)}: ${own?.status}, ${own?.payment_status}, ${own?.rejection_reason}.`,
          );
        },
      },
    ];
  },
};
