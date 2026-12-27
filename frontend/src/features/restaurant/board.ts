import { ACTIVE_STATUSES, awaitsAcceptance } from "@/features/orders/orderStatus";
import type { Order, OrderStatus } from "@/types/api";

/** A part of the board. */
export interface BoardSection {
  /** Name in the address, for example `?show=ready`. */
  key: string;
  title: string;
  /** Shown while there is no such order. */
  emptyText: string;
  /** Decides whether an order belongs here. */
  includes: (order: Order) => boolean;
}

/**
 * The parts of the board. Every active order belongs to exactly one of them. The three in which the
 * restaurant has something to do or to hand over come first.
 *
 * A placed order appears in two parts, depending on its payment, because the restaurant must not
 * begin with an unpaid one.
 */
export const BOARD_SECTIONS: BoardSection[] = [
  {
    key: "new",
    title: "Paid, waiting for you",
    emptyText: "Paid orders appear here. You have a limited time to accept them.",
    includes: awaitsAcceptance,
  },
  {
    key: "preparing",
    title: "Accepted, being prepared",
    emptyText: "Accepted orders appear here.",
    includes: (order) => order.status === "ACCEPTED",
  },
  {
    key: "ready",
    title: "Ready for pickup",
    emptyText: "Finished orders wait here for their rider.",
    includes: (order) => order.status === "READY",
  },
  {
    key: "awaiting-payment",
    title: "Awaiting payment",
    emptyText: "Orders that are not paid yet appear here.",
    includes: (order) => order.status === "PLACED" && !awaitsAcceptance(order),
  },
  {
    key: "picked-up",
    title: "Picked up",
    emptyText: "Orders on their way to the customer appear here.",
    includes: (order) => order.status === "PICKED_UP",
  },
];

/**
 * Statuses on the board. Delivered and cancelled orders have lists of their own, because those grow
 * forever.
 */
export const BOARD_STATUSES: readonly OrderStatus[] = ACTIVE_STATUSES;

/** The next step that the restaurant can take. */
export interface NextStep {
  status: "ACCEPTED" | "READY";
  label: string;
  /** While the request is running. */
  pendingLabel: string;
}

/**
 * Finds the step that a restaurant can take with an order.
 *
 * This only decides which button is shown. The backend has the same rules and refuses everything
 * else, whatever this page believes.
 *
 * @returns Null if it is somebody else's turn: the customer must pay, or a rider must come.
 */
export function findNextStep(order: Order): NextStep | null {
  if (awaitsAcceptance(order)) {
    return { status: "ACCEPTED", label: "Accept order", pendingLabel: "Accepting…" };
  }
  if (order.status === "ACCEPTED") {
    return { status: "READY", label: "Mark as ready", pendingLabel: "Marking…" };
  }
  return null;
}
