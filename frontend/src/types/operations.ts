/*
 * Answers of the control center, copied by hand from app/schemas/operations.py.
 *
 * Null always means "nobody knows", never "zero". A page has to say so instead of showing a 0.
 */
import type {
  CancellationReason,
  DispatchStatus,
  Location,
  OrderStatus,
  PaymentStatus,
  RejectionReason,
} from "@/types/api";

/** How far the orders are on their way: PostgreSQL, outbox, Redis Streams, dispatch worker. */
export interface PipelineCounts {
  /** Events that Redis has not confirmed yet. */
  events_waiting: number;
  /** Those of them with at least one failed attempt. */
  events_retrying: number;
  events_published: number;
  events_rejected: number;
  /** Orders that are looking for a rider right now. */
  jobs_searching: number;
  /** Those of them whose latest attempt had a technical failure. */
  jobs_failing: number;
  jobs_finished: number;
}

/** The most important numbers of a demonstration. Same as `OverviewResponse`. */
export interface OperationsOverview {
  /** All numbers belong to this moment. */
  measured_at: string;
  riders: {
    total: number;
    /** Null if Redis did not answer. */
    online: number | null;
    offline: number | null;
  };
  /** Places of all riders together. One place is one order. */
  capacity: {
    total: number;
    occupied: number;
    /** Also counts places of riders who are offline. */
    free: number;
    free_online: number | null;
  };
  orders: {
    total: number;
    /** Neither delivered nor cancelled. */
    active: number;
    /** Paid, and the restaurant has not answered yet. */
    awaiting_acceptance: number;
    /** When the first of them will be cancelled. Null if none is waiting. */
    next_acceptance_deadline: string | null;
    /** READY, and the search for a rider is not over. */
    awaiting_assignment: number;
    /** A rider has them, but has not delivered them yet. */
    assigned: number;
    delivered: number;
    cancelled: number;
    /** Contains every status, also those with zero orders. */
    by_status: Record<OrderStatus, number>;
  };
  /** Money of cancelled orders. */
  refunds: {
    /** Not given back yet, including those that are tried again. */
    pending: number;
    /** Pending ones with at least one failed attempt. */
    retrying: number;
    completed: number;
    /** All attempts have failed. A person must help. */
    failed: number;
  };
  /** Offers that a rider can accept right now. */
  open_offers: number;
  pipeline: PipelineCounts;
}

/** A rider with load and presence. These are two things: an offline rider can carry orders. */
export interface FleetRider {
  id: string;
  name: string;
  capacity: number;
  active_orders: number;
  free_capacity: number;
  open_offers: number;
  /** Null if Redis did not answer. */
  is_online: boolean | null;
  /** Last known position. It may be old. */
  location: Location | null;
  last_seen_at: string | null;
}

/** All riders of a demonstration. Same as `FleetResponse`. */
export interface FleetState {
  measured_at: string;
  /** False if Redis did not answer. Then everything about presence is null. */
  is_presence_known: boolean;
  /** A rider without a location for this long counts as offline. */
  online_timeout_seconds: number;
  /** How far from the restaurant dispatch looks for riders. */
  search_radius_km: number;
  riders: FleetRider[];
}

/** An order as the control center shows it, without address and price. */
export interface OperationsOrder {
  id: string;
  customer_id: string;
  restaurant_id: string;
  status: OrderStatus;
  payment_status: PaymentStatus;
  dispatch_status: DispatchStatus;
  rider_id: string | null;
  delivery_location: Location;
  paid_at: string | null;
  /** Until then the restaurant can accept the order. Null if it was never paid. */
  acceptance_deadline: string | null;
  cancelled_at: string | null;
  cancellation_reason: CancellationReason | null;
  rejection_reason: RejectionReason | null;
  refunded_at: string | null;
  created_at: string;
  updated_at: string;
}

/** One page of orders, newest first. */
export interface OperationsOrderPage {
  orders: OperationsOrder[];
  next_cursor: string | null;
}

/** What became of an offer. Same as `OfferStatus` in app/models/enums.py. */
export type OfferStatus = "PENDING" | "ACCEPTED" | "REJECTED" | "EXPIRED" | "CANCELLED";

/** A question to a rider. */
export interface OfferTrace {
  id: string;
  rider_id: string;
  status: OfferStatus;
  offered_at: string;
  expires_at: string;
  /** When the rider answered. No time is stored for a cancelled offer. */
  responded_at: string | null;
}

/** The event in the outbox that announces an order to dispatch. */
export interface EventTrace {
  created_at: string;
  /** When Redis had confirmed it. */
  published_at: string | null;
  rejected_at: string | null;
  attempts: number;
  last_error: string | null;
}

/** The search for a rider. */
export interface SearchTrace {
  created_at: string;
  /** How many times riders were asked. */
  offer_rounds: number;
  /** Technical failures in a row. */
  failures: number;
  /** When a worker looks at it again, or null when it is over. */
  next_step_at: string | null;
  finished_at: string | null;
  last_error: string | null;
}

/** What can happen to a refund. Same as `RefundEventType` in app/models/enums.py. */
export type RefundStepType =
  "REQUESTED" | "ATTEMPT_FAILED" | "SUCCEEDED" | "GAVE_UP" | "RETRY_REQUESTED";

/** The refund of a cancelled order. */
export interface RefundTrace {
  amount: number;
  reason: CancellationReason;
  requested_at: string;
  /** Failed attempts in a row. */
  failures: number;
  /** When a worker tries it again, or null if it is over. */
  next_attempt_at: string | null;
  refunded_at: string | null;
  failed_at: string | null;
  last_error: string | null;
  /** Oldest first. */
  steps: { type: RefundStepType; occurred_at: string; detail: string | null }[];
}

/** An order with everything that is stored about its way to a rider. */
export interface OrderTrace {
  order: OperationsOrder;
  /** Oldest first. */
  history: { status: OrderStatus; changed_at: string }[];
  /** Null before READY. */
  event: EventTrace | null;
  /** Null until a dispatch worker has received the event. */
  search: SearchTrace | null;
  /** Oldest first. */
  offers: OfferTrace[];
  /** Null unless a paid order was cancelled. */
  refund: RefundTrace | null;
}

/** What can happen to an order. Same as `ActivityKind` in app/repositories/operations.py. */
export type ActivityKind =
  | "PAYMENT_RECEIVED"
  | "STATUS_CHANGED"
  | "EVENT_CREATED"
  | "EVENT_PUBLISHED"
  | "EVENT_REJECTED"
  | "JOB_CREATED"
  | "OFFER_CREATED"
  | "OFFER_EXPIRED"
  | "OFFER_ACCEPTED"
  | "OFFER_CANCELLED"
  | "JOB_FINISHED"
  | "REFUND_REQUESTED"
  | "REFUND_ATTEMPT_FAILED"
  | "REFUND_SUCCEEDED"
  | "REFUND_GAVE_UP"
  | "REFUND_RETRY_REQUESTED";

/** Something that happened. */
export interface Activity {
  /** Never changes, and no other entry has it. */
  id: string;
  kind: ActivityKind;
  order_id: string;
  /**
   * The stored time. Null for a cancelled offer, because nobody stores that time. For an expired
   * offer, it is the deadline.
   */
  occurred_at: string | null;
  rider_id: string | null;
  /** Only for STATUS_CHANGED. */
  order_status: OrderStatus | null;
  /** Attempts to publish an event, or offer rounds of a finished search. */
  attempts: number | null;
  reason: string | null;
}

/** One page of the timeline, newest first. */
export interface ActivityPage {
  entries: Activity[];
  next_cursor: string | null;
  /** The timeline covers only this many of the newest orders. */
  max_orders: number;
}

/** A stretch between two stored times. Same as `TimingName` in app/services/operations.py. */
export type TimingName =
  | "READY_TO_PUBLISHED"
  | "READY_TO_FIRST_OFFER"
  | "READY_TO_ASSIGNED"
  | "OFFER_TO_ACCEPTED"
  | "CREATED_TO_DELIVERED";

/** How long a stretch took. Without orders, the durations are null. */
export interface Timing {
  name: TimingName;
  /** Orders in which both times are known. */
  count: number;
  shortest_ms: number | null;
  median_ms: number | null;
  longest_ms: number | null;
}

/** How fast the visitor's own orders were. A few real orders, not a performance test. */
export interface DispatchTimings {
  measured_at: string;
  /** Orders that were looked at. */
  orders: number;
  max_orders: number;
  first_order_at: string | null;
  timings: Timing[];
}

/** The two background programs. */
export type WorkerType = "outbox-publisher" | "dispatch-worker";

/**
 * What is known about a worker. Same as `WorkerState` in app/services/system_monitor.py:
 *
 * - `RUNNING`: reports regularly, and nothing is wrong.
 * - `DEGRADED`: reports regularly, and says that something is wrong.
 * - `STOPPED`: has said goodbye.
 * - `SILENT`: its reports have ended without a goodbye, for whatever reason.
 * - `NOT_SEEN`: none has reported within a day.
 * - `UNKNOWN`: Redis did not answer. The worker may be perfectly well.
 */
export type WorkerState =
  "RUNNING" | "DEGRADED" | "STOPPED" | "SILENT" | "NOT_SEEN" | "UNKNOWN";

/** All processes of one kind together. */
export interface WorkerSummary {
  type: WorkerType;
  state: WorkerState;
  /** Null if nobody knows. */
  running_instances: number | null;
  last_heartbeat_at: string | null;
  /** When a loop last finished a round without an error, even if there was nothing to do. */
  last_success_at: string | null;
}

/** The background workers, which all demonstrations share. */
export interface WorkersState {
  checked_at: string;
  /** A worker without a report for this long counts as silent. */
  silent_after_seconds: number;
  workers: WorkerSummary[];
}

/** One process, as an operator sees it. */
export interface WorkerInstance {
  /** Random name. A restarted worker has a new one. */
  id: string;
  state: WorkerState;
  last_heartbeat_at: string;
  started_at: string | null;
  last_success_at: string | null;
  /** Name of a loop, and what is wrong with it. */
  problems: Record<string, string>;
  /** Failed rounds within the last minutes. */
  recent_errors: number | null;
}

/** Queues and workers of all users together. Only for operators. Same as `SystemResponse`. */
export interface SystemState {
  checked_at: string;
  silent_after_seconds: number;
  workers: (WorkerSummary & { known_instances: number; instances: WorkerInstance[] })[];
  /** Null if PostgreSQL did not answer. The same holds for the next four. */
  outbox: {
    waiting: number;
    due: number;
    retrying: number;
    oldest_age_seconds: number | null;
  } | null;
  jobs: {
    unfinished: number;
    due: number;
    failing: number;
    failures: { reason: string; count: number }[];
  } | null;
  offers: { open: number; overdue: number } | null;
  /** Refunds that are not done, and those that have given up. */
  refunds: { open: number; due: number; retrying: number; failed: number } | null;
  rejected_messages: {
    count: number;
    is_limit_reached: boolean;
    latest_at: string | null;
  } | null;
  /** Null if Redis did not answer. */
  stream: { entries: number; undelivered: number | null; unconfirmed: number } | null;
}
