import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { config } from "@/config";
import { orderKeys } from "@/features/orders/useOrders";
import type { Actor } from "@/features/session/actor";
import {
  TrackingConnection,
  type TrackingView,
} from "@/features/tracking/TrackingConnection";
import type { Order, TrackingState } from "@/types/api";

const NOT_CONNECTED: TrackingView = { status: "connecting", state: null };

/**
 * Follows an order live while the component is on the page.
 *
 * @param customer - The customer who placed the order. Nobody else may follow it.
 * @returns The state of the connection, and the last state of the order that arrived through it.
 */
export function useOrderTracking(customer: Actor, orderId: string): TrackingView {
  // Remembers to whom the view belongs. After a change, the old one must not be shown even once.
  const [last, setLast] = useState<{
    customer: Actor;
    orderId: string;
    view: TrackingView;
  } | null>(null);

  useEffect(() => {
    const connection = new TrackingConnection({
      orderId,
      baseUrl: config.apiBaseUrl,
      connectTimeoutMs: config.apiTimeoutMs,
      getAccessToken: customer.getAccessToken,
      onChange: (view) => setLast({ customer, orderId, view }),
    });
    void connection.run();
    // Runs when the page is left, and before another order or session is followed.
    return () => connection.stop();
  }, [customer, orderId]);

  return last?.customer === customer && last.orderId === orderId
    ? last.view
    : NOT_CONNECTED;
}

/**
 * Puts what arrived live into the store of TanStack Query, so the whole page changes and not only
 * the map.
 *
 * It compares both sides whenever one of them changes. The answer to an ordinary request can
 * arrive after a newer live message, and must not win then.
 *
 * @param order - The order as the page shows it, or undefined while it is loading.
 * @param state - The last live message, or null if there was none.
 */
export function useLiveOrder(
  customer: Actor,
  order: Order | undefined,
  state: TrackingState | null,
) {
  const queryClient = useQueryClient();
  useEffect(() => {
    if (!order || !state) return;
    if (Date.parse(state.updated_at) <= Date.parse(order.updated_at)) return;
    const { status, payment_status, dispatch_status, rider_id, updated_at } = state;
    const { cancellation_reason } = state;
    const key = orderKeys.detail(customer, order.id);
    queryClient.setQueryData<Order>(key, {
      ...order,
      status,
      payment_status,
      dispatch_status,
      cancellation_reason,
      rider_id,
      updated_at,
    });
    // The stream does not contain everything, for example not the time of the payment. This
    // happens once per change of the order, not once per position.
    void queryClient.invalidateQueries({ queryKey: key });
  }, [queryClient, customer, order, state]);
}
