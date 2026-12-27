import type { StatusTone } from "@/components/common/StatusIndicator";
import type {
  DispatchStatus,
  Order,
  OrderStatus,
  PaymentStatus,
  RejectionReason,
} from "@/types/api";

/** A state in words, with the sign that belongs to it. */
export interface StatusText {
  tone: StatusTone;
  label: string;
}

/** The normal way of an order, in the only possible sequence. */
export const LIFECYCLE = [
  "PLACED",
  "ACCEPTED",
  "READY",
  "PICKED_UP",
  "DELIVERED",
] as const satisfies readonly OrderStatus[];

/** Orders that can still change. */
export const ACTIVE_STATUSES = [
  "PLACED",
  "ACCEPTED",
  "READY",
  "PICKED_UP",
] as const satisfies readonly OrderStatus[];

/** Whether an order is on its way: neither delivered nor cancelled. */
export function isActive(order: Pick<Order, "status">): boolean {
  return (ACTIVE_STATUSES as readonly OrderStatus[]).includes(order.status);
}

/**
 * Whether something about an order can still change by itself, so watching it makes sense. A
 * cancelled order is watched until its refund is done.
 */
export function canChange(order: Pick<Order, "status" | "payment_status">): boolean {
  return isActive(order) || order.payment_status === "REFUND_PENDING";
}

/** Whether a paid order waits for the decision of its restaurant. */
export function awaitsAcceptance(
  order: Pick<Order, "status" | "payment_status">,
): boolean {
  return order.status === "PLACED" && order.payment_status === "SUCCEEDED";
}

/** The stage of the food. It says nothing about the money or the search for a rider. */
export const ORDER_STATUS: Record<OrderStatus, StatusText> = {
  PLACED: { tone: "unknown", label: "Placed" },
  ACCEPTED: { tone: "ok", label: "Accepted" },
  READY: { tone: "ok", label: "Ready for pickup" },
  PICKED_UP: { tone: "ok", label: "Picked up" },
  DELIVERED: { tone: "ok", label: "Delivered" },
  CANCELLED: { tone: "down", label: "Cancelled" },
};

/** The state of the money. */
export const PAYMENT_STATUS: Record<PaymentStatus, StatusText> = {
  PENDING: { tone: "warning", label: "Payment pending" },
  SUCCEEDED: { tone: "ok", label: "Paid" },
  REFUND_PENDING: { tone: "warning", label: "Refund pending" },
  REFUNDED: { tone: "ok", label: "Refunded" },
  REFUND_FAILED: { tone: "down", label: "Refund failed" },
};

/** Why a restaurant can reject an order, in its own words. */
export const REJECTION_REASONS: Record<RejectionReason, string> = {
  ITEM_UNAVAILABLE: "An item is not available",
  KITCHEN_TOO_BUSY: "The kitchen is too busy",
  RESTAURANT_CLOSED: "The restaurant is closed",
  TECHNICAL_PROBLEM: "There is a technical problem",
};

/** The state of the search, once it has begun. */
export const DISPATCH_STATUS: Record<DispatchStatus, StatusText> = {
  NOT_STARTED: { tone: "unknown", label: "Waiting for dispatch" },
  SEARCHING: { tone: "warning", label: "Looking for a rider" },
  OFFER_PENDING: { tone: "warning", label: "Asking a rider" },
  ASSIGNED: { tone: "ok", label: "Rider assigned" },
  FAILED: { tone: "down", label: "Search ended without a rider" },
  COMPLETED: { tone: "ok", label: "Delivery completed" },
  CANCELLED: { tone: "down", label: "Search stopped" },
};

/**
 * Describes the search for a rider. The backend stores NOT_STARTED both while the food is being
 * prepared and in the moment after READY, but for people these are different things.
 */
export function describeDispatch(
  order: Pick<Order, "status" | "dispatch_status">,
): StatusText {
  // An order can only be cancelled before the food is ready, so nobody was ever looked for.
  if (order.status === "CANCELLED") return { tone: "unknown", label: "No rider needed" };
  if (order.dispatch_status === "NOT_STARTED" && order.status !== "READY") {
    return { tone: "planned", label: "Starts when the food is ready" };
  }
  return DISPATCH_STATUS[order.dispatch_status];
}

/** Orders that the rider still has to do something for. */
export const CARRIED_STATUSES = ["READY", "PICKED_UP"] as const satisfies OrderStatus[];
