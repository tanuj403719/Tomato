import { publicApiClient } from "@/api/client";
import { DEMO_HEADER } from "@/api/demo";
import { ApiError, toApiError } from "@/api/errors";
import type {
  ActivityKind,
  ActivityPage,
  DispatchTimings,
  FleetState,
  OperationsOrderPage,
  OperationsOverview,
  OrderTrace,
  SystemState,
  WorkersState,
} from "@/types/operations";
import type { DispatchStatus, OrderStatus } from "@/types/api";

/*
 * PART 1: the visitor's own demonstration.
 *
 * No request says which demonstration is meant. The backend finds that out through the cookie, so
 * there is nothing that somebody could change to see the data of others.
 */

/** Which part of a list is wanted. */
export interface PageRequest {
  /** Bookmark from the previous page, or null for the first page. */
  cursor: string | null;
  limit: number;
}

/**
 * Reads something about the visitor's own demonstration.
 *
 * All tabs of a browser share the cookie. If another tab has started a new demonstration, the
 * backend answers for the new one, while this page still shows the old one. The backend writes
 * into a header whose data it has sent, so the two are never mixed.
 *
 * @param sessionId - The demonstration on this page. It is only compared and never sent.
 * @param path - End of the address.
 * @throws ApiError with status 401 if the answer belongs to another demonstration.
 */
async function readOwn<T>(
  sessionId: string,
  path: string,
  signal?: AbortSignal,
  params?: URLSearchParams,
): Promise<T> {
  const { data, headers } = await publicApiClient.get<T>(`/api/demo/operations/${path}`, {
    signal,
    params,
  });
  const owner: unknown = headers["x-demo-session"];
  if (owner !== undefined && owner !== sessionId) {
    throw new ApiError({
      kind: "http",
      status: 401,
      message: "This demo session has ended.",
    });
  }
  return data;
}

/** Writes the wanted part of a list into the address. */
function toParams(
  { cursor, limit }: PageRequest,
  repeated: [name: string, values: readonly string[]][],
): URLSearchParams {
  // The backend expects a repeated name for several values: status=PLACED&status=READY.
  const params = new URLSearchParams(
    repeated.flatMap(([name, values]) => values.map((value) => [name, value])),
  );
  params.set("limit", String(limit));
  if (cursor) params.set("cursor", cursor);
  return params;
}

/** Reads the most important numbers. */
export function getOverview(sessionId: string, signal?: AbortSignal) {
  return readOwn<OperationsOverview>(sessionId, "overview", signal);
}

/** Reads all riders with position, presence and load. */
export function getFleet(sessionId: string, signal?: AbortSignal) {
  return readOwn<FleetState>(sessionId, "riders", signal);
}

/** Which orders are wanted. Empty lists mean all. */
export interface OrderFilter {
  statuses: readonly OrderStatus[];
  dispatchStatuses: readonly DispatchStatus[];
}

/** Reads one page of orders, newest first. */
export function listOperationsOrders(
  sessionId: string,
  { statuses, dispatchStatuses }: OrderFilter,
  page: PageRequest,
  signal?: AbortSignal,
) {
  const params = toParams(page, [
    ["status", statuses],
    ["dispatch_status", dispatchStatuses],
  ]);
  return readOwn<OperationsOrderPage>(sessionId, "orders", signal, params);
}

/** Reads an order with its history, its event, its search and its offers. */
export function getOrderTrace(sessionId: string, orderId: string, signal?: AbortSignal) {
  // The ID comes from the address bar, so it must not be able to change the path.
  return readOwn<OrderTrace>(sessionId, `orders/${encodeURIComponent(orderId)}`, signal);
}

/** Which entries of the timeline are wanted. */
export interface ActivityFilter {
  /** Empty means all. */
  kinds: readonly ActivityKind[];
  orderId: string | null;
}

/** Reads one page of the timeline, newest first. */
export function listActivity(
  sessionId: string,
  { kinds, orderId }: ActivityFilter,
  page: PageRequest,
  signal?: AbortSignal,
) {
  const params = toParams(page, [["kind", kinds]]);
  if (orderId) params.set("order_id", orderId);
  return readOwn<ActivityPage>(sessionId, "activity", signal, params);
}

/** Reads how long the steps of the visitor's own orders took. */
export function getDispatchTimings(sessionId: string, signal?: AbortSignal) {
  return readOwn<DispatchTimings>(sessionId, "metrics", signal);
}

/** Reads whether the background workers work. */
export function getWorkers(sessionId: string, signal?: AbortSignal) {
  return readOwn<WorkersState>(sessionId, "workers", signal);
}

/*
 * PART 2: the queues of the whole system, only for operators.
 *
 * They have a code and a cookie of their own. A demo session does not help here.
 */

/**
 * What this browser may know about the whole system:
 *
 * - `disabled`: the server has no access for operators.
 * - `signed-out`: nobody is signed in, or the time is over.
 * - `signed-in`: with the current numbers.
 */
export type OperatorView =
  | { access: "disabled" }
  | { access: "signed-out" }
  | { access: "signed-in"; system: SystemState };

/**
 * Reads the state of the whole system.
 *
 * "Not signed in" is an answer here and no error. It replaces the numbers in the store, so nothing
 * privileged stays there after the sign-in has expired.
 */
export async function getSystemState(signal?: AbortSignal): Promise<OperatorView> {
  try {
    const { data } = await publicApiClient.get<SystemState>("/api/operations/system", {
      signal,
    });
    return { access: "signed-in", system: data };
  } catch (thrown) {
    const error = toApiError(thrown);
    if (error.status === 401) return { access: "signed-out" };
    if (error.status === 404) return { access: "disabled" };
    throw error;
  }
}

/**
 * Signs in as an operator. The proof is an HttpOnly cookie, which no JavaScript can read.
 *
 * @param accessCode - The operator code. It travels in the body and is never stored.
 */
export async function signInOperator(accessCode: string): Promise<void> {
  await publicApiClient.post(
    "/api/operations/session",
    { access_code: accessCode },
    { headers: DEMO_HEADER },
  );
}

/** Deletes the cookie of the operator. */
export async function signOutOperator(): Promise<void> {
  await publicApiClient.delete("/api/operations/session", { headers: DEMO_HEADER });
}
