import { ChevronRight, ShoppingBag } from "lucide-react";
import { Link } from "react-router";
import { EmptyState } from "@/components/common/EmptyState";
import { ErrorState } from "@/components/common/ErrorState";
import { LoadingState } from "@/components/common/LoadingState";
import { StatusIndicator } from "@/components/common/StatusIndicator";
import { Button } from "@/components/ui/button";
import { customerOrderPath } from "@/config/portals";
import {
  awaitsAcceptance,
  ORDER_STATUS,
  PAYMENT_STATUS,
  type StatusText,
} from "@/features/orders/orderStatus";
import { useOrders } from "@/features/orders/useOrders";
import type { CustomerActor } from "@/features/session/actor";
import { useRestaurants } from "@/features/session/useRestaurants";
import { formatDateTime, formatMoney, shortId } from "@/lib/format";
import type { Order } from "@/types/api";

/** What a customer has to know about an order at a glance: the food, and the money if it matters. */
function summarize(order: Order): StatusText[] {
  if (order.status === "PLACED" && order.payment_status === "PENDING") {
    return [PAYMENT_STATUS.PENDING];
  }
  if (awaitsAcceptance(order)) {
    return [{ tone: "warning", label: "Waiting for the restaurant" }];
  }
  if (order.status === "CANCELLED" && order.payment_status !== "PENDING") {
    return [ORDER_STATUS.CANCELLED, PAYMENT_STATUS[order.payment_status]];
  }
  return [ORDER_STATUS[order.status]];
}

interface OrderHistoryProps {
  customer: CustomerActor;
  /** Number of the customer in the address. */
  customerNumber: number;
}

/** The customer's own orders, newest first. Each line leads to the details. */
export function OrderHistory({ customer, customerNumber }: OrderHistoryProps) {
  const restaurants = useRestaurants();
  const { orders, error, refetch, hasNextPage, fetchNextPage, isFetchingNextPage } =
    useOrders(customer, { poll: "while-active" });

  if (!orders) {
    return error ? (
      <ErrorState
        title="Your orders could not be loaded"
        message={error.message}
        onRetry={() => void refetch()}
      />
    ) : (
      <LoadingState label="Loading your orders" />
    );
  }
  if (orders.length === 0) {
    return (
      <EmptyState icon={ShoppingBag} title="No orders yet">
        The first order of {customer.name} appears here as soon as you place it.
      </EmptyState>
    );
  }
  return (
    <>
      <ul className="divide-y">
        {orders.map((order) => {
          const restaurant = restaurants.data?.find(
            ({ id }) => id === order.restaurant_id,
          );
          return (
            <li key={order.id}>
              <Link
                to={customerOrderPath(order.id, customerNumber)}
                className="grid grid-cols-[1fr_auto_auto] items-center gap-x-4 px-5 py-3.5 transition-colors hover:bg-muted"
              >
                <span>
                  <span className="block font-medium">{shortId(order.id)}</span>
                  <span className="block text-sm">{restaurant?.name}</span>
                  <span className="text-sm text-muted-foreground">
                    {formatDateTime(order.created_at)}
                  </span>
                </span>
                <span className="text-right">
                  <span className="block font-medium tabular-nums">
                    {formatMoney(order.total)}
                  </span>
                  {summarize(order).map(({ tone, label }) => (
                    <span key={label} className="block">
                      <StatusIndicator tone={tone}>{label}</StatusIndicator>
                    </span>
                  ))}
                </span>
                <ChevronRight
                  aria-hidden="true"
                  className="size-5 text-muted-foreground"
                />
              </Link>
            </li>
          );
        })}
      </ul>
      {hasNextPage && (
        <div className="border-t px-5 py-3">
          <Button
            variant="outline"
            size="sm"
            disabled={isFetchingNextPage}
            onClick={() => void fetchNextPage()}
          >
            {isFetchingNextPage ? "Loading…" : "Show older orders"}
          </Button>
        </div>
      )}
    </>
  );
}
