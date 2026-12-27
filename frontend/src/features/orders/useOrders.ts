import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query";
import { simulatePayment } from "@/api/demo";
import { isOutcomeUnknown, type ApiError } from "@/api/errors";
import {
  createOrder,
  getOrder,
  listOrders,
  rejectOrder,
  updateOrderStatus,
} from "@/api/orders";
import { canChange } from "@/features/orders/orderStatus";
import {
  forgetPendingOrder,
  readPendingOrder,
  savePendingOrder,
} from "@/features/orders/pendingOrder";
import { actorKey, type Actor } from "@/features/session/actor";
import { createUuid } from "@/lib/uuid";
import type {
  NewOrder,
  Order,
  OrderPage,
  OrderStatus,
  RejectionReason,
} from "@/types/api";

/**
 * Pause between two questions about orders that can still change. Only visible tabs ask; hidden
 * ones ask once when somebody returns. The page of a single order asks only while its live
 * connection does not work, see `useOrderTracking`.
 */
export const POLL_INTERVAL_MS = 4000;

/** Orders per request. */
const PAGE_SIZE = 20;

/** Names of all order data of an actor, in one place so that nobody misspells them. */
export const orderKeys = {
  /** Start of all names below. Marking it as outdated affects all of them. */
  all: (actor: Actor) => actorKey(actor, "orders"),
  list: (actor: Actor, statuses: readonly OrderStatus[]) =>
    actorKey(actor, "orders", "list", statuses),
  detail: (actor: Actor, orderId: string) => actorKey(actor, "orders", "detail", orderId),
};

/** What `useOrders` needs to know. */
interface UseOrdersOptions {
  /** Statuses to include. Empty means all. */
  statuses?: readonly OrderStatus[];
  /**
   * `always` also discovers new orders, which a restaurant needs. `while-active` stops when no
   * order in the list can change any more.
   */
  poll: "always" | "while-active" | "never";
}

/**
 * Reads the actor's orders page by page, newest first, and keeps them up to date.
 *
 * @returns The orders of all loaded pages, and `fetchNextPage` for more.
 */
export function useOrders(actor: Actor, { statuses = [], poll }: UseOrdersOptions) {
  const {
    data: orders,
    error,
    refetch,
    hasNextPage,
    fetchNextPage,
    isFetchingNextPage,
  } = useInfiniteQuery<OrderPage, ApiError, Order[], readonly unknown[], string | null>({
    queryKey: orderKeys.list(actor, statuses),
    queryFn: ({ pageParam, signal }) =>
      listOrders(actor.client, { statuses, cursor: pageParam, limit: PAGE_SIZE, signal }),
    initialPageParam: null,
    getNextPageParam: (lastPage) => lastPage.next_cursor,
    select: ({ pages }) => pages.flatMap((page) => page.orders),
    refetchInterval: ({ state }) => {
      if (poll === "never") return false;
      const loaded = state.data?.pages.flatMap((page) => page.orders) ?? [];
      return poll === "always" || loaded.some(canChange) ? POLL_INTERVAL_MS : false;
    },
  });
  // Not `...query`: TanStack Query remembers what is read here, and draws the component again when
  // it changes. Everything together changes several times for each answer.
  return { orders, error, refetch, hasNextPage, fetchNextPage, isFetchingNextPage };
}

/**
 * Reads one order, and asks again regularly until it is delivered, or cancelled and refunded.
 *
 * @param isLive - True while changes arrive by themselves. Asking would then be a waste.
 */
export function useOrder(actor: Actor, orderId: string, isLive = false) {
  return useQuery<Order, ApiError>({
    queryKey: orderKeys.detail(actor, orderId),
    queryFn: ({ signal }) => getOrder(actor.client, orderId, signal),
    refetchInterval: ({ state }) =>
      !isLive && state.data && canChange(state.data) ? POLL_INTERVAL_MS : false,
  });
}

/**
 * Puts an order that the backend just confirmed into the store, and marks all lists as outdated.
 *
 * "Invalidation" means: whatever is on the screen is read again now, and everything else when it
 * is needed next. So nobody has to calculate which list the order belongs to now.
 *
 * @returns A promise that ends when the visible lists are up to date.
 */
async function applyOrder(queryClient: QueryClient, actor: Actor, order: Order) {
  // A regular question that is still on its way would bring back the old state.
  await queryClient.cancelQueries({ queryKey: orderKeys.all(actor) });
  queryClient.setQueryData(orderKeys.detail(actor, order.id), order);
  await queryClient.invalidateQueries({ queryKey: actorKey(actor, "orders", "list") });
}

/**
 * Places orders, each one exactly once.
 *
 * Imagine that the order is saved, but the answer is lost. The customer sees an error and presses
 * the button again. The idempotency key tells the backend that both requests mean the same order.
 *
 * - The key is created with the first attempt.
 * - It is KEPT while we do not know whether the order exists: no answer, a timeout, a 5xx error.
 * - It is DROPPED after a clear answer: the order exists, or the request was refused.
 *
 * If the customer changes the form after a lost answer, the key is kept as well. If the first
 * order does exist, the backend then answers 409 instead of creating a second one.
 *
 * The key and the request are written down before the request is sent, so they also survive a
 * reload of the page, see `pendingOrder.ts`.
 */
export function useCreateOrder(customer: Actor) {
  const queryClient = useQueryClient();
  return useMutation<Order, ApiError, NewOrder>({
    mutationFn: (order) => {
      const pending = readPendingOrder(customer);
      const key = pending?.key ?? createUuid();
      // Keeps the first request. That is the one which may have arrived.
      if (!pending) savePendingOrder(customer, { key, order });
      return createOrder(customer.client, order, key);
    },
    onSuccess: async (order) => {
      forgetPendingOrder(customer);
      await applyOrder(queryClient, customer, order);
    },
    onError: async (error) => {
      // After a 401, the backend has not even looked at the key. An earlier attempt may still
      // have worked, so the key is kept as well.
      if (isOutcomeUnknown(error) || error.status === 401) return;
      forgetPendingOrder(customer);
      // The first attempt may have worked after all. Then the list shows it.
      if (error.status === 409) {
        await queryClient.invalidateQueries({ queryKey: orderKeys.all(customer) });
      }
    },
  });
}

/**
 * Pays for an order with simulated money.
 *
 * The page shows "paid" only after the backend has confirmed it. An optimistic update would show
 * it at once and take it back after a failure. That is fine for a "like", but not for money.
 */
export function useSimulatePayment(customer: Actor) {
  const queryClient = useQueryClient();
  return useMutation<Order, ApiError, string>({
    mutationFn: (orderId) => simulatePayment(customer.client, orderId),
    onSuccess: (order) => applyOrder(queryClient, customer, order),
    // After a lost answer, the order may be paid. Reading it again shows the truth.
    onError: () => queryClient.invalidateQueries({ queryKey: orderKeys.all(customer) }),
  });
}

/** What a restaurant or a rider wants to do with an order. */
export interface StatusChange {
  orderId: string;
  status: "ACCEPTED" | "READY" | "PICKED_UP" | "DELIVERED";
}

/** Why a restaurant does not want an order. */
export interface Rejection {
  orderId: string;
  reason: RejectionReason;
}

/** What happens after a change of an order. */
interface ChangeOrderOptions<T> {
  onSuccess?: (order: Order) => void;
  onError?: (error: ApiError, change: T) => void;
}

/**
 * Changes orders in the name of a restaurant or a rider, and shows the result everywhere.
 *
 * @param send - The request that makes the change.
 */
function useChangeOrder<T>(
  actor: Actor,
  send: (change: T) => Promise<Order>,
  { onSuccess, onError }: ChangeOrderOptions<T>,
) {
  const queryClient = useQueryClient();
  return useMutation<Order, ApiError, T>({
    mutationFn: send,
    onSuccess: (order) => {
      onSuccess?.(order);
      // Returned, so the button stays locked until the order has moved to its new place.
      return applyOrder(queryClient, actor, order);
    },
    onError: (error, change) => {
      onError?.(error, change);
      return queryClient.invalidateQueries({ queryKey: orderKeys.all(actor) });
    },
  });
}

/**
 * Moves orders to their next status.
 *
 * The backend alone decides whether that is possible. If somebody else was faster, it answers 409,
 * and the lists are read again to show the real state. The search for a rider, which begins after
 * READY, happens in the backend.
 *
 * @param actor - The restaurant, or the rider who delivers the order.
 */
export function useUpdateOrderStatus(
  actor: Actor,
  options: ChangeOrderOptions<StatusChange> = {},
) {
  return useChangeOrder(
    actor,
    ({ orderId, status }: StatusChange) =>
      updateOrderStatus(actor.client, orderId, status),
    options,
  );
}

/**
 * Rejects paid orders. The backend cancels the order, requests the refund, and tells the customer,
 * all of it in one step.
 *
 * It answers 409 if the restaurant has accepted the order already, or if the time is over.
 */
export function useRejectOrder(
  restaurant: Actor,
  options: ChangeOrderOptions<Rejection> = {},
) {
  return useChangeOrder(
    restaurant,
    ({ orderId, reason }: Rejection) => rejectOrder(restaurant.client, orderId, reason),
    options,
  );
}
