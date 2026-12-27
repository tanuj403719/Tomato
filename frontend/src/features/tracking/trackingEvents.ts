import type { SseEvent } from "@/api/sse";
import type { TrackedLocation, TrackingState } from "@/types/api";

/** An event of the tracking stream that we understand. */
export type TrackingEvent =
  /** The complete state of the order. `isFinal` means that nothing will follow. */
  | { kind: "state"; state: TrackingState; isFinal: boolean }
  /** The server has a problem, but keeps the stream open. */
  | { kind: "problem" }
  /** The server ends the stream before the delivery. */
  | { kind: "closed"; reason: string };

const ORDER_STATUSES = [
  "PLACED",
  "ACCEPTED",
  "READY",
  "PICKED_UP",
  "DELIVERED",
  "CANCELLED",
];
const PAYMENT_STATUSES = [
  "PENDING",
  "SUCCEEDED",
  "REFUND_PENDING",
  "REFUNDED",
  "REFUND_FAILED",
];
const CANCELLATION_REASONS = ["RESTAURANT_REJECTED", "RESTAURANT_ACCEPTANCE_TIMEOUT"];
const DISPATCH_STATUSES = [
  "NOT_STARTED",
  "SEARCHING",
  "OFFER_PENDING",
  "ASSIGNED",
  "FAILED",
  "COMPLETED",
  "CANCELLED",
];

/** Whether a value is an object with fields. */
function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Whether a value is a date in text form. */
function isDate(value: unknown): value is string {
  return typeof value === "string" && !Number.isNaN(Date.parse(value));
}

/** Whether a value is a position on the map. */
function isTrackedLocation(value: unknown): value is TrackedLocation {
  return (
    isRecord(value) &&
    typeof value.lat === "number" &&
    Math.abs(value.lat) <= 90 &&
    typeof value.lng === "number" &&
    Math.abs(value.lng) <= 180 &&
    isDate(value.recorded_at)
  );
}

/** Whether a value has the format of `TrackingState`. */
function isTrackingState(value: unknown): value is TrackingState {
  return (
    isRecord(value) &&
    typeof value.order_id === "string" &&
    ORDER_STATUSES.includes(value.status as string) &&
    PAYMENT_STATUSES.includes(value.payment_status as string) &&
    DISPATCH_STATUSES.includes(value.dispatch_status as string) &&
    (value.cancellation_reason === null ||
      CANCELLATION_REASONS.includes(value.cancellation_reason as string)) &&
    (value.rider_id === null || typeof value.rider_id === "string") &&
    (value.rider_location === null || isTrackedLocation(value.rider_location)) &&
    (value.rider_online === null || typeof value.rider_online === "boolean") &&
    isDate(value.updated_at)
  );
}

/**
 * Checks and translates an event.
 *
 * TypeScript only knows what we expect. What really arrives has to be checked, because a wrong
 * coordinate would otherwise crash the map.
 *
 * @param orderId - Order that is followed. Events about another one are refused.
 * @returns The event, or null if it is unknown or damaged. One bad event is no reason to end a
 *   stream that works.
 */
export function readTrackingEvent(
  event: SseEvent,
  orderId: string,
): TrackingEvent | null {
  let content: unknown;
  try {
    content = JSON.parse(event.data);
  } catch {
    return null;
  }
  switch (event.name) {
    case "snapshot":
    case "tracking_update":
    case "completed":
      return isTrackingState(content) && content.order_id === orderId
        ? { kind: "state", state: content, isFinal: event.name === "completed" }
        : null;
    case "tracking_unavailable":
      return { kind: "problem" };
    case "closed":
      return {
        kind: "closed",
        reason: isRecord(content) ? String(content.reason) : "unknown",
      };
    default:
      return null;
  }
}
