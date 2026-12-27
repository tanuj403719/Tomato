import axios, {
  AxiosError,
  AxiosHeaders,
  type AxiosAdapter,
  type AxiosResponse,
  type InternalAxiosRequestConfig,
} from "axios";
import { onTestFinished, vi } from "vitest";
import { publicApiClient } from "@/api/client";
import { FakeOperations } from "@/test/fakeOperations";
import type {
  CancellationReason,
  DemoRider,
  DemoSession,
  Location,
  NewOrder,
  Order,
  RejectionReason,
  RiderOffer,
  TrackedLocation,
  TrackingState,
} from "@/types/api";
import type { RefundStepType, RefundTrace } from "@/types/operations";

export const ACCESS_CODE = "right-access-code";

/** Seconds without a location after which a rider counts as offline. */
const ONLINE_SECONDS = 60;
/** The three restaurants of every session, in the sequence of the backend. */
export const RESTAURANTS = [
  {
    name: "Delhi Spice Kitchen",
    address: "Shop 12, North Market",
    location: { lat: 28.6, lng: 77 },
  },
  {
    name: "The Burger Junction",
    address: "Shop 8, South West Arcade",
    location: { lat: 28.59, lng: 77.005 },
  },
  {
    name: "Urban Pizza House",
    address: "Shop 5, South East Plaza",
    location: { lat: 28.595, lng: 77.01 },
  },
];
/** Time that a restaurant has to accept a paid order. */
export const ACCEPTANCE_SECONDS = 120;
/** Time that a refund takes. */
const REFUND_MS = 800;

/**
 * Rules that the fake backend can break on purpose. A scenario that also passes with a broken
 * backend would prove nothing, so the tests check that every one of these is noticed.
 */
type Mistake =
  | "two-winners"
  | "forgets-keys"
  | "ignores-distance"
  | "asks-offline"
  | "ignores-capacity"
  | "accepts-late"
  | "refunds-twice"
  | "forgets-refunds"
  | "dispatches-cancelled"
  | "mixes-customers";

/** An offer with what only the backend knows about it. */
export interface StoredOffer extends RiderOffer {
  rider_id: string;
  isAccepted: boolean;
}

/** An open live connection. */
interface OpenStream {
  orderId: string;
  controller: ReadableStreamDefaultController<Uint8Array>;
}

/** A request as the backend received it. */
interface ReceivedRequest {
  method: string;
  path: string;
  /** Everything after the question mark in the address. */
  params: URLSearchParams;
  token: string | null;
  idempotencyKey: string | null;
  body: unknown;
}

/** An answer that is given once instead of the normal one. */
type Disturbance =
  | { kind: "answer"; status: number; detail: string }
  /** The request never arrives. */
  | { kind: "lost-request" }
  /** The backend does the work, but its answer gets lost. The most dangerous case. */
  | { kind: "lost-answer" }
  /** The answer waits until the test calls `release`. */
  | { kind: "wait"; until: Promise<void> };

/** An answer with an error status. */
class Refusal extends Error {
  readonly status: number;
  readonly detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.status = status;
    this.detail = detail;
  }
}

/**
 * A small backend in memory, for tests of complete pages.
 *
 * It replaces only the last step of Axios, the network. Everything else is the real code: clients,
 * tokens, error handling and the store. Its rules are those of the real backend, reduced to what
 * the pages need. Whether they really agree is checked by the end-to-end test in a browser.
 */
export class FakeBackend {
  session: DemoSession | null = null;
  orders: Order[] = [];
  requests: ReceivedRequest[] = [];
  isDemoEnabled = true;
  /** Without it, every attempt to follow an order live fails. */
  isTrackingEnabled = true;
  offers: StoredOffer[] = [];
  /** Last position of every rider who has sent one. */
  positions = new Map<string, TrackedLocation>();
  streams: OpenStream[] = [];
  /** Time until an answer arrives, in milliseconds. */
  latencyMs = 0;
  readonly mistakes = new Set<Mistake>();
  /** Every status of every order with its time, oldest first. */
  readonly history = new Map<string, { status: Order["status"]; changed_at: string }[]>();
  /** Refunds of cancelled orders. */
  readonly refunds = new Map<string, RefundTrace>();
  /** Everything that only the control center asks for. */
  readonly operations = new FakeOperations(this);
  private sessionCount = 0;
  private tokenCount = 0;
  private keys = new Map<string, { id: string; body: string }>();
  private disturbances: { method: string; path: RegExp; what: Disturbance }[] = [];

  /** Creates a session as if the visitor had started it earlier. */
  startSession(changes: Partial<DemoSession> = {}): DemoSession {
    const number = ++this.sessionCount;
    this.session = {
      id: `session-${number}`,
      expires_in_seconds: 7200,
      tokens_expire_in_seconds: 900,
      customers: [1, 2, 3].map((customer) => ({
        id: `customer-${number}-${customer}`,
        name: `Demo Customer ${customer}`,
        address: `Example address: House ${customer}`,
        location: { lat: [28.61, 28.62, 28.63][customer - 1]!, lng: 77.03 },
        token: "",
      })),
      restaurants: RESTAURANTS.map(({ name }, index) => ({
        id: `restaurant-${number}-${index + 1}`,
        name,
        token: "",
      })),
      riders: [1, 2, 3].map((rider) => ({
        id: `rider-${number}-${rider}`,
        name: `Demo Rider ${rider}`,
        capacity: 3,
        token: "",
      })),
      location: { lat: 28.61, lng: 77.03 },
      ...changes,
    };
    return this.renewTokens();
  }

  /** Creates an order of the current session. */
  addOrder(changes: Partial<Order> = {}): Order {
    const number = this.orders.length + 1;
    const time = new Date(Date.now() - 60_000 + number).toISOString();
    const order: Order = {
      id: `${String(number).padStart(6, "0")}aa-0000-4000-8000-000000000000`,
      status: "PLACED",
      total: 100 * number,
      payment_status: "PENDING",
      dispatch_status: "NOT_STARTED",
      customer_id: this.session?.customers[0]?.id ?? "nobody",
      restaurant_id: this.session?.restaurants[0]?.id ?? "nobody",
      rider_id: null,
      delivery_address: "1 Test Street",
      delivery_location: { lat: 28.61, lng: 77.03 },
      paid_at: null,
      acceptance_deadline: null,
      cancelled_at: null,
      cancellation_reason: null,
      rejection_reason: null,
      refunded_at: null,
      created_at: time,
      updated_at: time,
      ...changes,
    };
    this.orders.push(order);
    this.history.set(order.id, [{ status: order.status, changed_at: time }]);
    return order;
  }

  /** Changes an order as if somebody else had done it. */
  change(id: string, changes: Partial<Order>): Order {
    const index = this.orders.findIndex((order) => order.id === id);
    const old = this.orders[index];
    if (!old) throw new Refusal(404, "Order not found");
    const order = { ...old, ...changes, updated_at: new Date().toISOString() };
    this.orders[index] = order;
    if (order.status !== old.status) {
      const { status, updated_at: changed_at } = order;
      this.history.get(id)!.push({ status, changed_at });
    }
    this.publish(order);
    return order;
  }

  /** Creates an order that waits for its restaurant. */
  addPaidOrder(changes: Partial<Order> = {}, secondsLeft = ACCEPTANCE_SECONDS): Order {
    const deadline = Date.now() + secondsLeft * 1000;
    return this.addOrder({
      payment_status: "SUCCEEDED",
      paid_at: new Date(deadline - ACCEPTANCE_SECONDS * 1000).toISOString(),
      acceptance_deadline: new Date(deadline).toISOString(),
      ...changes,
    });
  }

  /** Cancels a paid order, and writes down that the money has to go back. */
  cancel(
    id: string,
    reason: CancellationReason,
    rejection: RejectionReason | null = null,
  ): Order {
    const now = new Date().toISOString();
    const order = this.change(id, {
      status: "CANCELLED",
      payment_status: "REFUND_PENDING",
      dispatch_status: "CANCELLED",
      cancelled_at: now,
      cancellation_reason: reason,
      rejection_reason: rejection,
    });
    this.refunds.set(id, {
      amount: order.total,
      reason,
      requested_at: now,
      failures: 0,
      next_attempt_at: now,
      refunded_at: null,
      failed_at: null,
      last_error: null,
      steps: [],
    });
    this.addRefundStep(id, "REQUESTED");
    return order;
  }

  /** Writes down a step of a refund, for the page of the order and for the timeline. */
  addRefundStep(id: string, type: RefundStepType, detail: string | null = null) {
    const occurred_at = new Date().toISOString();
    this.refunds.get(id)!.steps.push({ type, occurred_at, detail });
    this.operations.record({
      kind: `REFUND_${type}`,
      order_id: id,
      occurred_at,
      reason: detail,
    });
  }

  /** Gives the money back, as the refund worker does. */
  finishRefund(id: string): Order {
    const refunded_at = new Date().toISOString();
    Object.assign(this.refunds.get(id)!, { refunded_at, next_attempt_at: null });
    this.addRefundStep(id, "SUCCEEDED");
    if (this.mistakes.has("refunds-twice")) this.addRefundStep(id, "SUCCEEDED");
    return this.change(id, { payment_status: "REFUNDED", refunded_at });
  }

  /** Does what the worker does regularly: cancels overdue orders, and gives money back. */
  settle() {
    for (const { id, status, payment_status, acceptance_deadline } of [...this.orders]) {
      const isOver =
        acceptance_deadline !== null && Date.parse(acceptance_deadline) <= Date.now();
      if (status === "PLACED" && payment_status === "SUCCEEDED" && isOver) {
        this.cancel(id, "RESTAURANT_ACCEPTANCE_TIMEOUT");
      } else if (
        payment_status === "REFUND_PENDING" &&
        !this.mistakes.has("forgets-refunds") &&
        Date.now() - Date.parse(this.refunds.get(id)!.requested_at) >= REFUND_MS
      ) {
        this.finishRefund(id);
      }
    }
  }

  /** Offers an order to a rider, as if the search for a rider had chosen them. */
  addOffer(rider: DemoRider, order: Order, seconds = 30): StoredOffer {
    const offer: StoredOffer = {
      offer_id: `offer-${this.offers.length + 1}`,
      order_id: order.id,
      rider_id: rider.id,
      isAccepted: false,
      offered_at: new Date().toISOString(),
      expires_at: new Date(Date.now() + seconds * 1000).toISOString(),
      restaurant: this.restaurantOf(order),
    };
    this.offers.push(offer);
    return offer;
  }

  /** Finds the public details of the restaurant of an order. */
  restaurantOf({ restaurant_id }: Order): (typeof RESTAURANTS)[number] {
    const index = this.session?.restaurants.findIndex(({ id }) => id === restaurant_id);
    return RESTAURANTS[Math.max(0, index ?? 0)]!;
  }

  /** Stores a position, as if the rider's phone had sent it. */
  moveRider(riderId: string, { lat, lng }: Location): TrackedLocation {
    const position = { lat, lng, recorded_at: new Date().toISOString() };
    this.positions.set(riderId, position);
    this.orders.filter((o) => o.rider_id === riderId).forEach((o) => this.publish(o));
    return position;
  }

  /** Whether a rider has sent a position recently. */
  isOnline(riderId: string): boolean {
    const seen = this.positions.get(riderId)?.recorded_at;
    return !!seen && Date.now() - Date.parse(seen) < ONLINE_SECONDS * 1000;
  }

  /** Writes text into all live connections of an order. */
  write(orderId: string, text: string) {
    for (const stream of this.streams) {
      if (stream.orderId === orderId) {
        stream.controller.enqueue(new TextEncoder().encode(text));
      }
    }
  }

  /** Breaks all live connections, as a network failure would. */
  dropStreams() {
    for (const { controller } of this.streams.splice(0)) {
      controller.error(new TypeError("network error"));
    }
  }

  /** Reports a change to everybody who follows the order. The last message ends the stream. */
  private publish(order: Order) {
    const isFinal =
      order.status === "DELIVERED" ||
      (order.status === "CANCELLED" && order.payment_status !== "REFUND_PENDING");
    this.write(
      order.id,
      this.toEvent(isFinal ? "completed" : "tracking_update", this.describe(order)),
    );
    if (!isFinal) return;
    for (const stream of this.streams.filter(({ orderId }) => orderId === order.id)) {
      stream.controller.close();
    }
    this.streams = this.streams.filter(({ orderId }) => orderId !== order.id);
  }

  /** Writes an event in the format of Server-Sent Events. */
  private toEvent(name: string, data: unknown): string {
    return `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`;
  }

  /** Describes an order for the live connection. The position is hidden after the delivery. */
  private describe(order: Order): TrackingState {
    const { rider_id, status, payment_status, dispatch_status, updated_at } = order;
    const { cancellation_reason } = order;
    const rider = status === "READY" || status === "PICKED_UP" ? rider_id : null;
    return {
      order_id: order.id,
      status,
      payment_status,
      dispatch_status,
      cancellation_reason,
      rider_id,
      rider_location: (rider && this.positions.get(rider)) || null,
      rider_online: rider ? this.isOnline(rider) : null,
      updated_at,
    };
  }

  /** Disturbs the next request with this method and path. */
  disturb(method: string, path: RegExp, what: Disturbance) {
    this.disturbances.push({ method, path, what });
  }

  /** Lets the next matching request wait. Returns the function that lets it continue. */
  hold(method: string, path: RegExp): () => void {
    let release = () => {};
    const until = new Promise<void>((resolve) => (release = resolve));
    this.disturb(method, path, { kind: "wait", until });
    return release;
  }

  /** Returns the received requests with this method and path. */
  received(method: string, path: RegExp): ReceivedRequest[] {
    return this.requests.filter(
      (request) => request.method === method && path.test(request.path),
    );
  }

  /** Finds out whether a request is to be disturbed, and in which way. */
  private takeDisturbance(method: string, path: string): Disturbance | null {
    const index = this.disturbances.findIndex(
      (entry) => entry.method === method && entry.path.test(path),
    );
    return index < 0 ? null : this.disturbances.splice(index, 1)[0]!.what;
  }

  /** Takes the place of `fetch`, which the website uses only for live connections. */
  readonly fetch = async (address: string, init: RequestInit): Promise<Response> => {
    const path = new URL(address, "http://test").pathname;
    const token = new Headers(init.headers).get("Authorization")?.replace("Bearer ", "");
    this.requests.push({
      method: "GET",
      path,
      params: new URLSearchParams(),
      token: token ?? null,
      idempotencyKey: null,
      body: undefined,
    });
    const what = this.takeDisturbance("GET", path);
    if (what?.kind === "wait") await what.until;
    if (what?.kind === "answer") return new Response("{}", { status: what.status });
    if (!this.isTrackingEnabled || what?.kind === "lost-request") {
      throw new TypeError("Failed to fetch");
    }
    const customer = this.session?.customers.find((each) => each.token === token);
    if (!customer) return new Response("{}", { status: 401 });
    const orderId = path.split("/").at(-2)!;
    const order = this.orders.find(({ id }) => id === orderId);
    if (!order) return new Response("{}", { status: 404 });
    if (order.customer_id !== customer.id) return new Response("{}", { status: 403 });
    const body = new ReadableStream<Uint8Array>({
      start: (controller) => {
        const stream = { orderId, controller };
        this.streams.push(stream);
        init.signal?.addEventListener("abort", () => {
          if (!this.streams.includes(stream)) return;
          this.streams = this.streams.filter((other) => other !== stream);
          controller.error(new DOMException("aborted", "AbortError"));
        });
      },
    });
    this.write(orderId, this.toEvent("snapshot", this.describe(order)));
    return new Response(body, { headers: { "Content-Type": "text/event-stream" } });
  };

  /** Takes the place of the network. */
  readonly adapter: AxiosAdapter = async (request) => {
    const url = new URL(axios.getUri(request), "http://test");
    const method = (request.method ?? "get").toUpperCase();
    const headers = AxiosHeaders.from(request.headers);
    /** Reads a header as text. */
    const header = (name: string) => headers.get(name)?.toString() ?? null;
    const received: ReceivedRequest = {
      method,
      path: url.pathname,
      params: url.searchParams,
      token: header("Authorization")?.replace("Bearer ", "") ?? null,
      idempotencyKey: header("Idempotency-Key"),
      body: typeof request.data === "string" ? JSON.parse(request.data) : undefined,
    };
    this.requests.push(received);

    const what = this.takeDisturbance(method, url.pathname);
    if (what?.kind === "wait") await what.until;
    if (what?.kind === "lost-request") throw this.networkError(request);
    if (this.latencyMs) {
      await new Promise((resolve) => setTimeout(resolve, this.latencyMs));
    }
    // A request that was cancelled meanwhile has no effect on the page any more.
    if (request.signal?.aborted) throw new axios.CanceledError();
    try {
      if (what?.kind === "answer") throw new Refusal(what.status, what.detail);
      const [status, data] = this.handle(
        received,
        url.searchParams,
        header("X-Demo-Request"),
      );
      if (what?.kind === "lost-answer") throw this.networkError(request);
      return this.respond(request, status, data);
    } catch (error) {
      if (!(error instanceof Refusal)) throw error;
      const response = this.respond(request, error.status, { detail: error.detail });
      throw new AxiosError("refused", "ERR_BAD_REQUEST", request, null, response);
    }
  };

  /** Finds out what a request wants, and does it. */
  private handle(
    { method, path, token, body, idempotencyKey }: ReceivedRequest,
    params: URLSearchParams,
    demoHeader: string | null,
  ): [number, unknown] {
    if (path === "/health") {
      return [200, { status: "healthy", dependencies: { postgres: "up", redis: "up" } }];
    }
    if (path.startsWith("/api/demo")) {
      if (!this.isDemoEnabled) throw new Refusal(404, "Not Found");
      if (method !== "GET" && !demoHeader) throw new Refusal(403, "Header is required");
    }
    if (path === "/api/demo/session") {
      if (method === "GET") return [200, { session: this.session && this.renewTokens() }];
      if (method === "DELETE") {
        this.session = null;
        return [204, ""];
      }
      if (this.session) return [200, this.renewTokens()];
      if ((body as { access_code: string }).access_code !== ACCESS_CODE) {
        throw new Refusal(403, "The access code is not correct");
      }
      return [201, this.startSession()];
    }
    if (path.startsWith("/api/operations/")) {
      return this.handleOperator(method, path, body, demoHeader);
    }
    if (!this.session) throw new Refusal(401, "There is no active demo session");
    if (path.startsWith("/api/demo/operations/")) {
      const view = path.slice("/api/demo/operations/".length);
      const answer = this.operations.answer(view, params);
      if (answer === null) throw new Refusal(404, "Order not found");
      return [200, answer];
    }
    if (path === "/api/demo/restaurants") {
      const restaurants = this.session.restaurants.map(({ id }, index) => {
        const { name, address, location } = RESTAURANTS[index]!;
        return { id, name, address, latitude: location.lat, longitude: location.lng };
      });
      return [200, { restaurants }];
    }

    // The token decides who is asking, exactly as in the real backend.
    const rider = this.session.riders.find((candidate) => candidate.token === token);
    const customer = this.session.customers.find((each) => each.token === token);
    const restaurant = this.session.restaurants.find((each) => each.token === token);
    if (!customer && !restaurant && !rider) throw new Refusal(401, "Invalid token");
    const role = rider ? "RIDER" : customer ? "CUSTOMER" : "RESTAURANT";
    if (path.startsWith("/api/riders/")) {
      const [, , , riderId, ...rest] = path.split("/");
      if (rider?.id !== riderId) throw new Refusal(403, "Your role is not allowed");
      return this.handleRider(rider!, method, rest, body);
    }
    const own = this.orders.filter((order) =>
      customer
        ? order.customer_id === customer.id || this.mistakes.has("mixes-customers")
        : rider
          ? order.rider_id === rider.id
          : order.restaurant_id === restaurant!.id,
    );
    if (path === "/api/orders" && method === "GET") {
      const statuses = params.getAll("status");
      const start = Number(params.get("cursor") ?? 0);
      const end = start + Number(params.get("limit"));
      const matching = own
        .filter(({ status }) => statuses.length === 0 || statuses.includes(status))
        .reverse();
      const cursor = end < matching.length ? String(end) : null;
      return [200, { orders: matching.slice(start, end), next_cursor: cursor }];
    }
    if (path === "/api/orders") {
      if (!customer) throw new Refusal(403, "Your role is not allowed");
      return this.create(customer.id, body as NewOrder, idempotencyKey!);
    }

    const id = decodeURIComponent(
      path.split("/").find((part) => /^\d{6}aa-/.test(part)) ?? "",
    );
    const order = own.find((candidate) => candidate.id === id);
    if (!order) {
      if (!this.orders.some((each) => each.id === id)) {
        throw new Refusal(404, "Order not found");
      }
      throw new Refusal(403, "You do not have access to this order");
    }
    if (path.endsWith("/payment")) {
      if (role !== "CUSTOMER") throw new Refusal(403, "Your role is not allowed");
      // A repeated message changes nothing, above all not the deadline.
      if (order.paid_at) return [200, order];
      const now = Date.now();
      return [
        200,
        this.change(id, {
          payment_status: "SUCCEEDED",
          paid_at: new Date(now).toISOString(),
          acceptance_deadline: new Date(now + ACCEPTANCE_SECONDS * 1000).toISOString(),
        }),
      ];
    }
    const isTooLate =
      (order.status === "PLACED" || order.status === "CANCELLED") &&
      order.acceptance_deadline !== null &&
      Date.parse(order.acceptance_deadline) <= Date.now();
    if (path.endsWith("/reject")) {
      if (role !== "RESTAURANT") throw new Refusal(403, "Your role is not allowed");
      if (order.cancellation_reason === "RESTAURANT_REJECTED") return [200, order];
      if (order.status !== "PLACED") {
        throw new Refusal(409, `Order cannot change from ${order.status} to CANCELLED`);
      }
      if (!order.paid_at) throw new Refusal(409, "Order has not been paid");
      if (isTooLate) throw new Refusal(409, "The time to accept this order is over");
      const { reason } = body as { reason: RejectionReason };
      return [200, this.cancel(id, "RESTAURANT_REJECTED", reason)];
    }
    if (path.endsWith("/status")) {
      const { status } = body as { status: Order["status"] };
      const isAllowed =
        role === "RIDER"
          ? (status === "PICKED_UP" && order.status === "READY") ||
            (status === "DELIVERED" && order.status === "PICKED_UP")
          : (status === "ACCEPTED" && order.status === "PLACED") ||
            (status === "READY" && order.status === "ACCEPTED");
      if (!isAllowed && !(isTooLate && this.mistakes.has("accepts-late"))) {
        throw new Refusal(409, `Order cannot change from ${order.status} to ${status}`);
      }
      if (!order.paid_at) throw new Refusal(409, "Order has not been paid");
      if (isTooLate && !this.mistakes.has("accepts-late")) {
        throw new Refusal(409, "The time to accept this order is over");
      }
      const isDone = status === "DELIVERED";
      return [
        200,
        this.change(id, { status, ...(isDone && { dispatch_status: "COMPLETED" }) }),
      ];
    }
    return [200, order];
  }

  /** Counts what a rider carries. */
  countActive(riderId: string): number {
    return this.orders.filter(
      ({ rider_id, status }) =>
        rider_id === riderId && (status === "READY" || status === "PICKED_UP"),
    ).length;
  }

  /** Lists the offers that a rider can accept right now. */
  openOffers(rider: DemoRider): StoredOffer[] {
    return this.offers.filter(
      (offer) =>
        offer.rider_id === rider.id &&
        !this.isTaken(offer) &&
        Date.parse(offer.expires_at) > Date.now() &&
        this.countActive(rider.id) < rider.capacity,
    );
  }

  /** Whether somebody has got the order of an offer already. */
  private isTaken(offer: StoredOffer): boolean {
    return !!this.orders.find(({ id }) => id === offer.order_id)?.rider_id;
  }

  /** Answers the requests of a rider's phone. */
  private handleRider(
    rider: DemoRider,
    method: string,
    [what, offerId]: string[],
    body: unknown,
  ): [number, unknown] {
    if (!what) {
      const position = this.positions.get(rider.id);
      return [
        200,
        {
          id: rider.id,
          name: rider.name,
          capacity: rider.capacity,
          active_orders: this.countActive(rider.id),
          is_online: this.isOnline(rider.id),
          location: position ? { lat: position.lat, lng: position.lng } : null,
          last_seen_at: position?.recorded_at ?? null,
        },
      ];
    }
    if (what === "location") {
      const position = this.moveRider(rider.id, body as Location);
      return [200, { rider_id: rider.id, ...position }];
    }
    if (method === "GET") {
      return [
        200,
        this.openOffers(rider).map(
          ({ offer_id, order_id, offered_at, expires_at, restaurant }) => ({
            offer_id,
            order_id,
            offered_at,
            expires_at,
            restaurant,
          }),
        ),
      ];
    }
    const offer = this.offers.find(
      (candidate) => candidate.offer_id === offerId && candidate.rider_id === rider.id,
    );
    if (!offer) throw new Refusal(404, "Offer not found");
    if (!offer.isAccepted) {
      if (this.isTaken(offer) && !this.mistakes.has("two-winners")) {
        throw new Refusal(409, "Order was already assigned to a rider");
      }
      if (Date.parse(offer.expires_at) <= Date.now()) {
        throw new Refusal(409, "Offer has expired");
      }
      if (!this.isOnline(rider.id))
        throw new Refusal(409, "You are offline. Send your location, then try again");
      if (this.countActive(rider.id) >= rider.capacity) {
        throw new Refusal(409, "You already have the maximum number of active orders");
      }
      offer.isAccepted = true;
      this.change(offer.order_id, { rider_id: rider.id, dispatch_status: "ASSIGNED" });
    }
    const { offer_id, order_id } = offer;
    return [200, { offer_id, order_id, rider_id: rider.id, status: "ACCEPTED" }];
  }

  /** Answers the requests of operators. The demo session does not matter here. */
  private handleOperator(
    method: string,
    path: string,
    body: unknown,
    demoHeader: string | null,
  ): [number, unknown] {
    const { operations } = this;
    if (operations.operatorCode === null) throw new Refusal(404, "Not Found");
    if (path === "/api/operations/session") {
      if (!demoHeader) throw new Refusal(403, "Header is required");
      if (method === "DELETE") {
        operations.isOperatorSignedIn = false;
        return [204, ""];
      }
      if ((body as { access_code: string }).access_code !== operations.operatorCode) {
        throw new Refusal(403, "The operator code is not correct");
      }
      operations.isOperatorSignedIn = true;
      return [200, { expires_in_seconds: 1800 }];
    }
    if (!operations.isOperatorSignedIn) {
      throw new Refusal(401, "Operator sign-in required");
    }
    return [200, operations.system];
  }

  /** Creates an order, or returns the one that belongs to the key. */
  private create(
    customer_id: string,
    body: NewOrder,
    idempotencyKey: string,
  ): [number, unknown] {
    const key = `${customer_id} ${idempotencyKey}`;
    const known = this.keys.get(key);
    if (known && !this.mistakes.has("forgets-keys")) {
      if (known.body !== JSON.stringify(body)) {
        throw new Refusal(
          409,
          "Idempotency-Key was already used with a different request",
        );
      }
      return [200, this.orders.find(({ id }) => id === known.id)];
    }
    const order = this.addOrder({
      customer_id,
      restaurant_id: body.restaurant_id,
      delivery_address: body.delivery_address,
      delivery_location: body.delivery_location,
      total: body.total,
    });
    this.keys.set(key, { id: order.id, body: JSON.stringify(body) });
    return [201, order];
  }

  /** Issues new tokens, as the real backend does on every request for the session. */
  private renewTokens(): DemoSession {
    const session = this.session!;
    const number = ++this.tokenCount;
    /** Gives every actor of a list a new token of their own. */
    const renew = <T extends { id: string }>(actors: T[]) =>
      actors.map((actor) => ({ ...actor, token: `${actor.id}-token-${number}` }));
    this.session = {
      ...session,
      customers: renew(session.customers),
      restaurants: renew(session.restaurants),
      riders: renew(session.riders),
    };
    return this.session;
  }

  /** Builds the error of a broken connection. */
  private networkError(request: InternalAxiosRequestConfig): AxiosError {
    return new AxiosError("Network Error", "ERR_NETWORK", request);
  }

  /**
   * Builds an answer. The copy keeps the page from sharing objects with the backend. The header
   * tells the control center whose data it gets.
   */
  private respond(
    config: InternalAxiosRequestConfig,
    status: number,
    data: unknown,
  ): AxiosResponse {
    const headers: Record<string, string> = {};
    if (config.url?.startsWith("/api/demo/operations/") && this.session) {
      headers["x-demo-session"] = this.session.id;
    }
    return { status, statusText: "", headers, config, data: structuredClone(data) };
  }
}

/** Lets all HTTP clients of the website talk to a fake backend until the test ends. */
export function startFakeBackend(): FakeBackend {
  const backend = new FakeBackend();
  const before = [axios.defaults.adapter, publicApiClient.defaults.adapter];
  // New clients copy the defaults. The public one exists already.
  axios.defaults.adapter = backend.adapter;
  publicApiClient.defaults.adapter = backend.adapter;
  vi.stubGlobal("fetch", backend.fetch);
  onTestFinished(() => {
    vi.unstubAllGlobals();
    axios.defaults.adapter = before[0];
    publicApiClient.defaults.adapter = before[1];
  });
  return backend;
}
