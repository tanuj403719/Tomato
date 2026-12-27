import { awaitsAcceptance } from "@/features/orders/orderStatus";
import type { FakeBackend } from "@/test/fakeBackend";
import type { Order } from "@/types/api";
import type {
  Activity,
  FleetRider,
  FleetState,
  OperationsOrder,
  OperationsOverview,
  OrderTrace,
  PipelineCounts,
  SystemState,
  Timing,
  TimingName,
  WorkersState,
  WorkerState,
  WorkerType,
} from "@/types/operations";

export const OPERATOR_CODE = "right-operator-code";

const TIMING_NAMES: TimingName[] = [
  "READY_TO_PUBLISHED",
  "READY_TO_FIRST_OFFER",
  "READY_TO_ASSIGNED",
  "OFFER_TO_ACCEPTED",
  "CREATED_TO_DELIVERED",
];

/** Removes what the control center does not get to see: the price and the address. */
function toOperationsOrder(order: Order): OperationsOrder {
  const visible: Partial<Order> = { ...order };
  delete visible.total;
  delete visible.delivery_address;
  return visible as OperationsOrder;
}

/** Leafs through a list. The bookmark is simply the number of the next entry. */
function takePage<T>(entries: T[], params: URLSearchParams): [T[], string | null] {
  const start = Number(params.get("cursor") ?? 0);
  const end = start + Number(params.get("limit"));
  return [entries.slice(start, end), end < entries.length ? String(end) : null];
}

/**
 * Answers the requests of the control center in tests.
 *
 * Riders, orders and offers are those of the fake backend, so the numbers follow them as in the
 * real one. What the fake backend does not do itself, such as sending events, is set by the test.
 */
export class FakeOperations {
  /** Records of the timeline, oldest first. */
  activity: Activity[] = [];
  /** Way of the events. */
  pipeline: PipelineCounts = {
    events_waiting: 0,
    events_retrying: 0,
    events_published: 0,
    events_rejected: 0,
    jobs_searching: 0,
    jobs_failing: 0,
    jobs_finished: 0,
  };
  /** Parts of the page of an order that only the workers write. */
  traces = new Map<string, Partial<OrderTrace>>();
  timings: Timing[] = TIMING_NAMES.map((name) => ({
    name,
    count: 0,
    shortest_ms: null,
    median_ms: null,
    longest_ms: null,
  }));
  workers: Record<WorkerType, WorkerState> = {
    "outbox-publisher": "RUNNING",
    "dispatch-worker": "RUNNING",
  };
  /** Set to true to hide everything that is stored in Redis. */
  isRedisDown = false;

  /** Null switches the access for operators off. */
  operatorCode: string | null = OPERATOR_CODE;
  isOperatorSignedIn = false;
  system: SystemState = {
    checked_at: "2026-12-27T10:00:00Z",
    silent_after_seconds: 20,
    workers: [],
    outbox: { waiting: 41, due: 40, retrying: 3, oldest_age_seconds: 75 },
    jobs: {
      unfinished: 12,
      due: 2,
      failing: 1,
      failures: [{ reason: "TimeoutError", count: 1 }],
    },
    offers: { open: 9, overdue: 0 },
    refunds: { open: 6, due: 1, retrying: 2, failed: 0 },
    rejected_messages: { count: 0, is_limit_reached: false, latest_at: null },
    stream: { entries: 5000, undelivered: 7, unconfirmed: 4 },
  };

  private readonly backend: FakeBackend;

  constructor(backend: FakeBackend) {
    this.backend = backend;
  }

  /** Orders of the current session. The backend also keeps those of earlier ones. */
  private get orders(): Order[] {
    const customers = this.backend.session?.customers.map(({ id }) => id) ?? [];
    return this.backend.orders.filter(({ customer_id }) =>
      customers.includes(customer_id),
    );
  }

  /** Adds a record to the timeline. */
  record(entry: Partial<Activity> & Pick<Activity, "kind" | "order_id">): Activity {
    const activity: Activity = {
      id: `${entry.kind}:${this.activity.length + 1}`,
      occurred_at: new Date().toISOString(),
      rider_id: null,
      order_status: null,
      attempts: null,
      reason: null,
      ...entry,
    };
    this.activity.push(activity);
    return activity;
  }

  /** Answers a request for a visitor's own demo, or returns null for an unknown address. */
  answer(view: string, params: URLSearchParams): unknown {
    const orderId = /^orders\/(.+)$/.exec(view)?.[1];
    if (orderId) return this.trace(decodeURIComponent(orderId));
    switch (view) {
      case "overview":
        return this.overview();
      case "riders":
        return this.fleet();
      case "orders":
        return this.listOrders(params);
      case "activity":
        return this.timeline(params);
      case "metrics":
        return {
          measured_at: new Date().toISOString(),
          orders: this.orders.length,
          max_orders: 200,
          first_order_at: this.orders[0]?.created_at ?? null,
          timings: this.timings,
        };
      case "workers":
        return this.workerStates();
      default:
        return null;
    }
  }

  /** Describes the riders. */
  private fleet(): FleetState {
    return {
      measured_at: new Date().toISOString(),
      is_presence_known: !this.isRedisDown,
      online_timeout_seconds: 60,
      search_radius_km: 3,
      riders: this.backend.session!.riders.map((rider): FleetRider => {
        const position = this.isRedisDown
          ? undefined
          : this.backend.positions.get(rider.id);
        const active = this.backend.countActive(rider.id);
        return {
          id: rider.id,
          name: rider.name,
          capacity: rider.capacity,
          active_orders: active,
          free_capacity: rider.capacity - active,
          open_offers: this.backend.openOffers(rider).length,
          is_online: this.isRedisDown ? null : this.backend.isOnline(rider.id),
          location: position ? { lat: position.lat, lng: position.lng } : null,
          last_seen_at: position?.recorded_at ?? null,
        };
      }),
    };
  }

  /** Counts everything. */
  private overview(): OperationsOverview {
    const { riders } = this.fleet();
    const { orders } = this;
    const online = riders.filter((rider) => rider.is_online);
    /** Counts the orders with a status. */
    const count = (status: Order["status"]) =>
      orders.filter((order) => order.status === status).length;
    /** Counts the orders with a payment status. */
    const countMoney = (status: Order["payment_status"]) =>
      orders.filter((order) => order.payment_status === status).length;
    const waiting = orders.filter(awaitsAcceptance);
    /** Adds up a number of all riders. */
    const sum = (list: FleetRider[], read: (rider: FleetRider) => number) =>
      list.reduce((total, rider) => total + read(rider), 0);
    return {
      measured_at: new Date().toISOString(),
      riders: {
        total: riders.length,
        online: this.isRedisDown ? null : online.length,
        offline: this.isRedisDown ? null : riders.length - online.length,
      },
      capacity: {
        total: sum(riders, (rider) => rider.capacity),
        occupied: sum(riders, (rider) => rider.active_orders),
        free: sum(riders, (rider) => rider.free_capacity),
        free_online: this.isRedisDown
          ? null
          : sum(online, (rider) => rider.free_capacity),
      },
      orders: {
        total: orders.length,
        active: orders.length - count("DELIVERED") - count("CANCELLED"),
        awaiting_acceptance: waiting.length,
        next_acceptance_deadline:
          waiting.flatMap((order) => order.acceptance_deadline ?? []).sort()[0] ?? null,
        awaiting_assignment: orders.filter(
          ({ status, dispatch_status }) =>
            status === "READY" &&
            ["NOT_STARTED", "SEARCHING", "OFFER_PENDING"].includes(dispatch_status),
        ).length,
        assigned: orders.filter(({ dispatch_status }) => dispatch_status === "ASSIGNED")
          .length,
        delivered: count("DELIVERED"),
        cancelled: count("CANCELLED"),
        by_status: {
          PLACED: count("PLACED"),
          ACCEPTED: count("ACCEPTED"),
          READY: count("READY"),
          PICKED_UP: count("PICKED_UP"),
          DELIVERED: count("DELIVERED"),
          CANCELLED: count("CANCELLED"),
        },
      },
      refunds: {
        pending: countMoney("REFUND_PENDING"),
        retrying: orders.filter(
          ({ id, payment_status }) =>
            payment_status === "REFUND_PENDING" &&
            (this.backend.refunds.get(id)?.failures ?? 0) > 0,
        ).length,
        completed: countMoney("REFUNDED"),
        failed: countMoney("REFUND_FAILED"),
      },
      open_offers: sum(riders, (rider) => rider.open_offers),
      pipeline: this.pipeline,
    };
  }

  /** Lists orders, newest first. */
  private listOrders(params: URLSearchParams) {
    const statuses = params.getAll("status");
    const searches = params.getAll("dispatch_status");
    const matching = this.orders
      .filter(
        ({ status, dispatch_status }) =>
          (!statuses.length || statuses.includes(status)) &&
          (!searches.length || searches.includes(dispatch_status)),
      )
      .map(toOperationsOrder)
      .reverse();
    const [orders, next_cursor] = takePage(matching, params);
    return { orders, next_cursor };
  }

  /** Lists the timeline, newest first. */
  private timeline(params: URLSearchParams) {
    const kinds = params.getAll("kind");
    const orderId = params.get("order_id");
    const own = new Set(this.orders.map(({ id }) => id));
    const matching = this.activity
      .filter(
        ({ kind, order_id }) =>
          own.has(order_id) &&
          (!kinds.length || kinds.includes(kind)) &&
          (!orderId || order_id === orderId),
      )
      .reverse();
    const [entries, next_cursor] = takePage(matching, params);
    return { entries, next_cursor, max_orders: 500 };
  }

  /** Describes one order, or returns null if the demo has no such order. */
  private trace(orderId: string): OrderTrace | null {
    const order = this.orders.find(({ id }) => id === orderId);
    if (!order) return null;
    return {
      order: toOperationsOrder(order),
      history: this.backend.history.get(orderId)!,
      event: null,
      search: null,
      offers: [],
      refund: this.backend.refunds.get(orderId) ?? null,
      ...this.traces.get(orderId),
    };
  }

  /** Describes the workers. */
  private workerStates(): WorkersState {
    const now = new Date().toISOString();
    return {
      checked_at: now,
      silent_after_seconds: 20,
      workers: (Object.keys(this.workers) as WorkerType[]).map((type) => {
        const state = this.isRedisDown ? "UNKNOWN" : this.workers[type];
        const isRunning = state === "RUNNING" || state === "DEGRADED";
        return {
          type,
          state,
          running_instances: state === "UNKNOWN" ? null : isRunning ? 1 : 0,
          last_heartbeat_at: state === "UNKNOWN" || state === "NOT_SEEN" ? null : now,
          last_success_at: isRunning ? now : null,
        };
      }),
    };
  }
}
