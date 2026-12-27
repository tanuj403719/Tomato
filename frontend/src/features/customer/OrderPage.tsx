import { ArrowLeft, RefreshCw } from "lucide-react";
import { Link, useParams } from "react-router";
import { ErrorState } from "@/components/common/ErrorState";
import { Fact, FactList, FullId } from "@/components/common/FactList";
import { LoadingState } from "@/components/common/LoadingState";
import { Notice } from "@/components/common/Notice";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { customerPortal } from "@/config/portals";
import { PaymentPanel } from "@/features/customer/PaymentPanel";
import { CancellationNotice } from "@/features/orders/CancellationNotice";
import { OrderTimeline } from "@/features/orders/OrderTimeline";
import { canChange } from "@/features/orders/orderStatus";
import { useOrder } from "@/features/orders/useOrders";
import type { CustomerActor } from "@/features/session/actor";
import { useActiveDemo } from "@/features/session/DemoSessionContext";
import { useChosenActor } from "@/features/session/useChosenActor";
import { useRestaurants } from "@/features/session/useRestaurants";
import type { TrackingView } from "@/features/tracking/TrackingConnection";
import { TrackingPanel } from "@/features/tracking/TrackingPanel";
import { useLiveOrder, useOrderTracking } from "@/features/tracking/useOrderTracking";
import { PortalLayout } from "@/layouts/PortalLayout";
import { formatDateTime, formatMoney, shortId } from "@/lib/format";
import type { Order } from "@/types/api";

/** Everything the customer may know about one order. */
function OrderDetails({
  order,
  customer,
  tracking,
}: {
  order: Order;
  customer: CustomerActor;
  tracking: TrackingView;
}) {
  const restaurants = useRestaurants();
  const restaurant = restaurants.data?.find(({ id }) => id === order.restaurant_id);

  return (
    <div className="grid items-start gap-4 md:grid-cols-2">
      <Card aria-labelledby="progress-title">
        <CardHeader>
          <CardTitle id="progress-title">Progress</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <OrderTimeline
            status={order.status}
            times={order.cancelled_at ? { CANCELLED: order.cancelled_at } : undefined}
          />
          {order.status === "CANCELLED" && <CancellationNotice order={order} />}
        </CardContent>
      </Card>

      <PaymentPanel order={order} customer={customer} />
      <TrackingPanel order={order} tracking={tracking} restaurant={restaurant} />

      <Card aria-labelledby="facts-title" className="md:col-span-2">
        <CardHeader>
          <CardTitle id="facts-title">Order details</CardTitle>
        </CardHeader>
        <FactList className="px-5 py-1.5">
          <Fact name="Customer">{customer.name}</Fact>
          <Fact name="Restaurant">
            {restaurant?.name ?? shortId(order.restaurant_id)}
          </Fact>
          <Fact name="Total">{formatMoney(order.total)}</Fact>
          <Fact name="Delivery address">{order.delivery_address}</Fact>
          <Fact name="Created">{formatDateTime(order.created_at)}</Fact>
          <Fact name="Last updated">{formatDateTime(order.updated_at)}</Fact>
          <Fact name="Full order ID">
            <FullId>{order.id}</FullId>
          </Fact>
          {order.rider_id && (
            <Fact name="Full rider ID">
              <FullId>{order.rider_id}</FullId>
            </Fact>
          )}
        </FactList>
      </Card>
    </div>
  );
}

/** Loads one order and keeps it up to date while it can still change. */
function LoadedOrder({
  orderId,
  customer,
}: {
  orderId: string;
  customer: CustomerActor;
}) {
  const tracking = useOrderTracking(customer, orderId);
  // The regular questions are only a replacement for the time in which nothing arrives live.
  const isLive = tracking.status === "live" || tracking.status === "completed";
  const { data: order, error, refetch, isFetching } = useOrder(customer, orderId, isLive);
  useLiveOrder(customer, order, tracking.state);

  if (!order) {
    return (
      <Card>
        {error ? (
          <ErrorState
            title="This order could not be loaded"
            message={error.message}
            onRetry={error.isTemporary ? () => void refetch() : undefined}
          />
        ) : (
          <LoadingState label="Loading the order" lines={6} />
        )}
      </Card>
    );
  }
  return (
    <>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-2xl font-semibold">Order {shortId(order.id)}</h2>
        {canChange(order) && (
          // Not disabled while it works: a disabled button would lose the keyboard focus.
          <Button variant="outline" size="sm" onClick={() => void refetch()}>
            <RefreshCw aria-hidden="true" className={isFetching ? "animate-spin" : ""} />
            Refresh
          </Button>
        )}
      </div>
      {error && (
        <Notice tone="warning" className="mb-4">
          This may be out of date. {error.message}
        </Notice>
      )}
      <OrderDetails order={order} customer={customer} tracking={tracking} />
    </>
  );
}

/** The way back, and the order as the chosen customer sees it. */
function CustomerOrder({ orderId }: { orderId: string }) {
  const { customers } = useActiveDemo();
  const { chosen: customer, number } = useChosenActor(customers, "customer");
  return (
    <>
      <Link
        to={`${customerPortal.path}?customer=${number}`}
        className="mb-5 inline-flex items-center gap-2 rounded-sm py-1 font-medium underline decoration-border-strong underline-offset-4 hover:decoration-foreground"
      >
        <ArrowLeft aria-hidden="true" className="size-4" />
        All orders of {customer.name} and new order
      </Link>
      <LoadedOrder
        key={`${customer.id} ${orderId}`}
        orderId={orderId}
        customer={customer}
      />
    </>
  );
}

/**
 * Page of a single order. Its address can be bookmarked, but only the customer who has placed the
 * order can open it. The backend refuses everybody else, also the two other demo customers.
 */
export function OrderPage() {
  const { orderId = "" } = useParams();
  return (
    <PortalLayout portal={customerPortal} guide="customerOrder" width="narrow">
      <CustomerOrder orderId={orderId} />
    </PortalLayout>
  );
}
