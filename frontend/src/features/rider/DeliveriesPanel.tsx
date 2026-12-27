import { PackageCheck } from "lucide-react";
import { EmptyState } from "@/components/common/EmptyState";
import { ErrorState } from "@/components/common/ErrorState";
import { Fact, FactList } from "@/components/common/FactList";
import { LoadingState } from "@/components/common/LoadingState";
import { Notice } from "@/components/common/Notice";
import { StatusIndicator } from "@/components/common/StatusIndicator";
import { formatLocation } from "@/components/map/mapPoints";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { CARRIED_STATUSES, ORDER_STATUS } from "@/features/orders/orderStatus";
import { useOrders, useUpdateOrderStatus } from "@/features/orders/useOrders";
import type { Destination } from "@/features/rider/simulation/RiderSimulator";
import { useRefreshRider } from "@/features/rider/useRider";
import type { RiderActor } from "@/features/session/actor";
import { shortId } from "@/lib/format";
import type { Order, Restaurant, RiderStatus } from "@/types/api";

/** One order the rider carries, and the next step. */
function DeliveryItem({
  order,
  rider,
  restaurant,
  onRide,
}: {
  order: Order;
  rider: RiderActor;
  restaurant: Restaurant | undefined;
  onRide: (destination: Destination) => void;
}) {
  const refresh = useRefreshRider(rider);
  const { mutate, isPending, error } = useUpdateOrderStatus(rider, {
    // A delivery makes room for another order, so the capacity is read again as well.
    onSuccess: () => void refresh(),
  });
  const id = shortId(order.id);
  const isCollected = order.status === "PICKED_UP";
  const { tone, label } = ORDER_STATUS[order.status];
  const pickup = restaurant && { lat: restaurant.latitude, lng: restaurant.longitude };
  const destination: Destination | undefined = isCollected
    ? { label: `Customer of ${id}`, location: order.delivery_location }
    : pickup && { label: restaurant.name, location: pickup };

  return (
    <li aria-label={`Delivery ${id}`} className="space-y-3 p-5">
      <div className="flex flex-wrap items-baseline justify-between gap-3">
        <h3 className="text-xl font-semibold">{id}</h3>
        <StatusIndicator tone={tone}>{label}</StatusIndicator>
      </div>
      <FactList>
        <Fact name="Pickup">
          {restaurant?.name ?? shortId(order.restaurant_id)}
          {pickup && (
            <span className="block font-normal tabular-nums">
              {formatLocation(pickup)}
            </span>
          )}
        </Fact>
        <Fact name="Deliver to">
          {order.delivery_address}
          <span className="block font-normal tabular-nums">
            {formatLocation(order.delivery_location)}
          </span>
        </Fact>
      </FactList>
      {error && !isPending && (
        <Notice tone="down">
          <p className="font-medium">The step was not confirmed.</p>
          <p>{error.message}</p>
        </Notice>
      )}
      <div className="flex flex-wrap gap-3">
        <Button
          disabled={isPending}
          onClick={() =>
            mutate({ orderId: order.id, status: isCollected ? "DELIVERED" : "PICKED_UP" })
          }
        >
          {isPending
            ? "Saving…"
            : isCollected
              ? "Mark as delivered"
              : "Mark as picked up"}
        </Button>
        {destination && (
          <Button variant="outline" onClick={() => onRide(destination)}>
            {isCollected ? "Ride to the customer" : "Ride to the restaurant"}
          </Button>
        )}
      </div>
    </li>
  );
}

interface DeliveriesPanelProps {
  rider: RiderActor;
  /** Capacity as counted by the backend, or undefined while it is loading. */
  status: RiderStatus | undefined;
  restaurants: Restaurant[];
  /** Sends the simulated rider somewhere. */
  onRide: (destination: Destination) => void;
}

/** Everything the rider carries at the moment. */
export function DeliveriesPanel({
  rider,
  status,
  restaurants,
  onRide,
}: DeliveriesPanelProps) {
  const { orders, error, refetch } = useOrders(rider, {
    statuses: CARRIED_STATUSES,
    poll: "always",
  });
  return (
    <Card aria-labelledby="deliveries-title">
      <CardHeader>
        <CardTitle id="deliveries-title">Deliveries</CardTitle>
        {status && (
          <Badge>
            {status.active_orders} of {status.capacity} places used,{" "}
            {Math.max(0, status.capacity - status.active_orders)} free
          </Badge>
        )}
      </CardHeader>
      {orders ? (
        orders.length ? (
          <ul className="divide-y">
            {orders.map((order) => (
              <DeliveryItem
                key={order.id}
                order={order}
                rider={rider}
                restaurant={restaurants.find(({ id }) => id === order.restaurant_id)}
                onRide={onRide}
              />
            ))}
          </ul>
        ) : (
          <EmptyState icon={PackageCheck} title="Nothing to deliver">
            Orders appear here after you have accepted their offer.
          </EmptyState>
        )
      ) : error ? (
        <ErrorState
          title="The deliveries could not be loaded"
          message={error.message}
          onRetry={() => void refetch()}
        />
      ) : (
        <LoadingState label="Loading deliveries" />
      )}
    </Card>
  );
}
