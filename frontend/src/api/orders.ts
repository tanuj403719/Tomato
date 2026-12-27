import type { AxiosInstance } from "axios";
import type {
  NewOrder,
  Order,
  OrderPage,
  OrderStatus,
  RejectionReason,
} from "@/types/api";

/*
 * Every function needs the client of an actor. There is no default, so nobody can forget to
 * decide in whose name a request is sent.
 */

/** Which part of the list is wanted. */
interface ListOrdersOptions {
  /** Statuses to include. Empty means all. */
  statuses: readonly OrderStatus[];
  /** Bookmark from the previous page, or null for the first page. */
  cursor: string | null;
  limit: number;
  signal?: AbortSignal;
}

/** Reads one page of the actor's own orders. The backend decides whose they are by the token. */
export async function listOrders(
  client: AxiosInstance,
  { statuses, cursor, limit, signal }: ListOrdersOptions,
): Promise<OrderPage> {
  // The backend expects a repeated name: status=PLACED&status=READY.
  const params = new URLSearchParams(statuses.map((status) => ["status", status]));
  params.set("limit", String(limit));
  if (cursor) params.set("cursor", cursor);
  const { data } = await client.get<OrderPage>("/api/orders", { params, signal });
  return data;
}

/** Reads one order. */
export async function getOrder(
  client: AxiosInstance,
  orderId: string,
  signal?: AbortSignal,
): Promise<Order> {
  // The ID can come from the address bar, so it must not be able to change the path.
  const { data } = await client.get<Order>(`/api/orders/${encodeURIComponent(orderId)}`, {
    signal,
  });
  return data;
}

/** Answer to a request that places an order. */
export interface PlacedOrder {
  order: Order;
  /** HTTP status: 201 for a new order, 200 for one that existed already under this key. */
  status: number;
}

/**
 * Places an order, and also returns the HTTP status.
 *
 * @param idempotencyKey - Unique for this order. If the same request arrives twice with the same
 *   key, the backend returns the first order instead of creating a second one.
 */
export async function placeOrder(
  client: AxiosInstance,
  order: NewOrder,
  idempotencyKey: string,
): Promise<PlacedOrder> {
  const { data, status } = await client.post<Order>("/api/orders", order, {
    headers: { "Idempotency-Key": idempotencyKey },
  });
  return { order: data, status };
}

/** Places an order. For pages that do not care whether the backend already knew it. */
export async function createOrder(
  client: AxiosInstance,
  order: NewOrder,
  idempotencyKey: string,
): Promise<Order> {
  return (await placeOrder(client, order, idempotencyKey)).order;
}

/** Asks the backend to move an order to its next status. The backend may refuse. */
export async function updateOrderStatus(
  client: AxiosInstance,
  orderId: string,
  status: OrderStatus,
): Promise<Order> {
  const { data } = await client.post<Order>(`/api/orders/${orderId}/status`, { status });
  return data;
}

/**
 * Rejects a paid order, as its restaurant. The backend cancels it and gives the money back.
 *
 * Doing it twice changes nothing: the first reason stays, and there is only one refund.
 */
export async function rejectOrder(
  client: AxiosInstance,
  orderId: string,
  reason: RejectionReason,
): Promise<Order> {
  const { data } = await client.post<Order>(`/api/orders/${orderId}/reject`, { reason });
  return data;
}
