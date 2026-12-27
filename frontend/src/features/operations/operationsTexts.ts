import { REJECTION_REASONS, type StatusText } from "@/features/orders/orderStatus";
import type { OrderStatus, RejectionReason } from "@/types/api";
import type {
  Activity,
  ActivityKind,
  FleetRider,
  OfferStatus,
  RefundStepType,
  TimingName,
  WorkerState,
  WorkerType,
} from "@/types/operations";

/*
 * Everything the control center says about states, in one place. So a state has the same name on
 * every page.
 */

/** The two background programs. */
export const WORKERS: Record<WorkerType, { name: string; purpose: string }> = {
  "outbox-publisher": {
    name: "Outbox publisher",
    purpose: "Passes events on to Redis",
  },
  "dispatch-worker": {
    name: "Dispatch worker",
    purpose: "Finds riders, watches the deadlines of restaurants, sends refunds",
  },
};

/** What is known about a worker. "No heartbeat" does not say why: nobody knows that. */
export const WORKER_STATE: Record<WorkerState, StatusText> = {
  RUNNING: { tone: "ok", label: "Running" },
  DEGRADED: { tone: "warning", label: "Running with errors" },
  STOPPED: { tone: "down", label: "Stopped" },
  SILENT: { tone: "down", label: "No heartbeat" },
  NOT_SEEN: { tone: "unknown", label: "Not seen today" },
  UNKNOWN: { tone: "unknown", label: "Unknown" },
};

/** What became of an offer. */
export const OFFER_STATUS: Record<OfferStatus, StatusText> = {
  PENDING: { tone: "warning", label: "Waiting for an answer" },
  ACCEPTED: { tone: "ok", label: "Accepted" },
  REJECTED: { tone: "down", label: "Rejected" },
  EXPIRED: { tone: "unknown", label: "Expired" },
  CANCELLED: { tone: "unknown", label: "Cancelled" },
};

/**
 * Describes whether a rider is reachable. This says nothing about how many orders they carry.
 *
 * @param rider - What the backend knows.
 * @param isStale - True if the last answer of the backend is old. Then "online" is only a memory.
 */
export function describePresence(
  { is_online, last_seen_at }: Pick<FleetRider, "is_online" | "last_seen_at">,
  isStale: boolean,
): StatusText {
  if (is_online === null) return { tone: "unknown", label: "Presence unknown" };
  if (is_online) {
    return isStale
      ? { tone: "unknown", label: "Was online" }
      : { tone: "ok", label: "Online" };
  }
  return {
    tone: "unknown",
    label: last_seen_at ? "Offline" : "Offline, no location yet",
  };
}

/** The stations of an order on its way to a rider, in this sequence. Then the way of the money. */
export type Stage = "api" | "outbox" | "stream" | "worker" | "refund";

/** Names of the stations. */
export const STAGES: Record<Stage, string> = {
  api: "API and PostgreSQL",
  outbox: "Outbox",
  stream: "Redis Streams",
  worker: "Dispatch worker",
  refund: "Refund worker",
};

/** What each kind of entry is called in the filter, and where it happens. */
export const ACTIVITY_KINDS: Record<ActivityKind, { name: string; stage: Stage }> = {
  STATUS_CHANGED: { name: "Order status changed", stage: "api" },
  PAYMENT_RECEIVED: { name: "Payment received", stage: "api" },
  EVENT_CREATED: { name: "Event written to the outbox", stage: "outbox" },
  EVENT_PUBLISHED: { name: "Event published to Redis", stage: "stream" },
  EVENT_REJECTED: { name: "Event rejected", stage: "outbox" },
  JOB_CREATED: { name: "Search started", stage: "worker" },
  OFFER_CREATED: { name: "Offer sent", stage: "worker" },
  OFFER_EXPIRED: { name: "Offer expired", stage: "worker" },
  OFFER_ACCEPTED: { name: "Offer accepted", stage: "api" },
  OFFER_CANCELLED: { name: "Offer cancelled", stage: "worker" },
  JOB_FINISHED: { name: "Search finished", stage: "worker" },
  REFUND_REQUESTED: { name: "Refund requested", stage: "refund" },
  REFUND_ATTEMPT_FAILED: { name: "Refund attempt failed", stage: "refund" },
  REFUND_SUCCEEDED: { name: "Refund completed", stage: "refund" },
  REFUND_GAVE_UP: { name: "Refund gave up", stage: "refund" },
  REFUND_RETRY_REQUESTED: { name: "Refund started again", stage: "refund" },
};

/** Sentences for the steps of the food. */
const STATUS_SENTENCES: Record<OrderStatus, string> = {
  PLACED: "Order placed",
  ACCEPTED: "The restaurant accepted the order",
  READY: "The food is ready",
  PICKED_UP: "The rider picked up the food",
  DELIVERED: "Order delivered",
  CANCELLED: "Order cancelled",
};

/** An entry of the timeline in words. */
export interface ActivityText extends StatusText {
  /** More about it, or undefined. */
  detail?: string;
}

/** Writes a number with its noun: "1 attempt", "2 attempts". */
export function countOf(count: number, noun: string, plural = `${noun}s`): string {
  return `${count} ${count === 1 ? noun : plural}`;
}

/** Describes a step of a refund. */
export function describeRefundStep(
  type: RefundStepType,
  detail: string | null,
): ActivityText {
  switch (type) {
    case "REQUESTED":
      return {
        tone: "ok",
        label: "Refund requested",
        detail: "In the same transaction as the cancellation, so none can be forgotten.",
      };
    case "ATTEMPT_FAILED":
      return {
        tone: "warning",
        label: "Refund attempt failed",
        detail: `It is tried again by itself.${detail ? ` Problem: ${detail}.` : ""}`,
      };
    case "SUCCEEDED":
      return { tone: "ok", label: "Refund completed" };
    case "GAVE_UP":
      return {
        tone: "down",
        label: "Refund gave up",
        detail: "All attempts have failed. A person has to look at it.",
      };
    case "RETRY_REQUESTED":
      return { tone: "ok", label: "A person started the refund again" };
  }
}

/**
 * Says why an order was cancelled.
 *
 * @param reason - As the backend has stored it: "RESTAURANT_ACCEPTANCE_TIMEOUT", or
 *   "RESTAURANT_REJECTED: KITCHEN_TOO_BUSY".
 */
function describeCancellation(reason: string | null): ActivityText {
  const [kind, detail] = (reason ?? "").split(": ");
  if (kind === "RESTAURANT_ACCEPTANCE_TIMEOUT") {
    return {
      tone: "down",
      label: "Order cancelled: not accepted in time",
      detail: "The deadline of the restaurant was over.",
    };
  }
  if (kind === "RESTAURANT_REJECTED") {
    const words = REJECTION_REASONS[detail as RejectionReason] as string | undefined;
    return {
      tone: "down",
      label: "The restaurant rejected the order",
      detail: words && `${words}.`,
    };
  }
  return { tone: "down", label: STATUS_SENTENCES.CANCELLED };
}

/**
 * Describes an entry of the timeline.
 *
 * @param activity - The record of the backend.
 * @param riderName - Name of the rider in it, if there is one.
 */
export function describeActivity(activity: Activity, riderName: string): ActivityText {
  const { kind, order_status, attempts, reason } = activity;
  switch (kind) {
    case "PAYMENT_RECEIVED":
      return { tone: "ok", label: "Payment received" };
    case "STATUS_CHANGED":
      if (order_status === "CANCELLED") return describeCancellation(reason);
      return {
        tone: "ok",
        label: order_status ? STATUS_SENTENCES[order_status] : "Order status changed",
      };
    case "EVENT_CREATED":
      return {
        tone: "ok",
        label: "Event written to the outbox",
        detail: "In the same transaction as the status, so neither can get lost alone.",
      };
    case "EVENT_PUBLISHED":
      return {
        tone: "ok",
        label: "Event published to Redis Streams",
        detail:
          attempts && attempts > 1
            ? `It took ${countOf(attempts, "attempt")}.`
            : undefined,
      };
    case "EVENT_REJECTED":
      return {
        tone: "down",
        label: "Event rejected",
        detail: `It cannot be sent${reason ? `: ${reason}` : ""}. A person has to look at it.`,
      };
    case "JOB_CREATED":
      return { tone: "ok", label: "A dispatch worker started the search" };
    case "OFFER_CREATED":
      return { tone: "ok", label: `Offer sent to ${riderName}` };
    case "OFFER_EXPIRED":
      return {
        tone: "warning",
        label: `Offer to ${riderName} expired`,
        detail: "There was no answer in time, so the search continues.",
      };
    case "OFFER_ACCEPTED":
      return {
        tone: "ok",
        label: `${riderName} accepted and got the order`,
        detail: "The first valid acceptance wins.",
      };
    case "OFFER_CANCELLED":
      return {
        tone: "unknown",
        label: `Offer to ${riderName} cancelled`,
        detail: "The order was no longer available. The time of this is not stored.",
      };
    case "JOB_FINISHED":
      return {
        tone: reason ? "warning" : "ok",
        label: "Search finished",
        detail: [
          attempts !== null && `After ${countOf(attempts, "round")} of offers.`,
          reason && `Reason: ${reason}.`,
        ]
          .filter(Boolean)
          .join(" "),
      };
    case "REFUND_REQUESTED":
      return describeRefundStep("REQUESTED", reason);
    case "REFUND_ATTEMPT_FAILED":
      return describeRefundStep("ATTEMPT_FAILED", reason);
    case "REFUND_SUCCEEDED":
      return describeRefundStep("SUCCEEDED", reason);
    case "REFUND_GAVE_UP":
      return describeRefundStep("GAVE_UP", reason);
    case "REFUND_RETRY_REQUESTED":
      return describeRefundStep("RETRY_REQUESTED", reason);
  }
}

/** What each measured stretch means, and what makes it long. */
export const TIMINGS: Record<TimingName, { name: string; meaning: string }> = {
  READY_TO_PUBLISHED: {
    name: "Ready to event in Redis",
    meaning: "How long the outbox publisher needs.",
  },
  READY_TO_FIRST_OFFER: {
    name: "Ready to first offer",
    meaning: "Also contains the search of the dispatch worker.",
  },
  READY_TO_ASSIGNED: {
    name: "Ready to rider assigned",
    meaning: "Also contains the time in which a rider decides.",
  },
  OFFER_TO_ACCEPTED: {
    name: "Offer to acceptance",
    meaning: "Only the time in which the rider decided.",
  },
  CREATED_TO_DELIVERED: {
    name: "Placed to delivered",
    meaning: "The whole way, with payment, cooking and riding.",
  },
};
