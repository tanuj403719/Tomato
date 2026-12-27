import { Notice } from "@/components/common/Notice";
import { StatusIndicator } from "@/components/common/StatusIndicator";
import { MapPanel } from "@/components/map/MapPanel";
import type { MapPoint } from "@/components/map/mapPoints";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  describeDispatch,
  isActive,
  type StatusText,
} from "@/features/orders/orderStatus";
import type {
  TrackingStatus,
  TrackingView,
} from "@/features/tracking/TrackingConnection";
import { formatDateTime, shortId } from "@/lib/format";
import type { Order, Restaurant } from "@/types/api";

/** The state of the connection in words. */
const CONNECTION: Record<TrackingStatus, StatusText> = {
  connecting: { tone: "loading", label: "Connecting" },
  live: { tone: "ok", label: "Live" },
  reconnecting: { tone: "warning", label: "Reconnecting" },
  unavailable: { tone: "down", label: "Tracking unavailable" },
  completed: { tone: "ok", label: "Delivery completed" },
};

interface TrackingPanelProps {
  order: Order;
  tracking: TrackingView;
  /** Undefined while it is loading. */
  restaurant: Restaurant | undefined;
}

/**
 * Where the delivery is: the rider, the map, and how current all of that is.
 *
 * A position is only shown as current if the connection is live AND the rider is online. In every
 * other case, it is called the last known position. A wrong "live" would be worse than none.
 */
export function TrackingPanel({ order, tracking, restaurant }: TrackingPanelProps) {
  const { status, state } = tracking;
  const dispatch = describeDispatch(order);
  const isMoving = isActive(order) && order.rider_id !== null;
  // The backend hides the position before the assignment and after the delivery.
  const position = isMoving ? (state?.rider_location ?? null) : null;
  const isCurrent = status === "live" && state?.rider_online === true;
  // A cancelled order is followed until the refund is done. "Delivery completed" would be wrong.
  const connection: StatusText =
    order.status === "CANCELLED" && status === "completed"
      ? { tone: "unknown", label: "Tracking has ended" }
      : CONNECTION[status];

  const points: MapPoint[] = [
    ...(restaurant
      ? [
          {
            id: "restaurant",
            kind: "restaurant" as const,
            label: restaurant.name,
            location: { lat: restaurant.latitude, lng: restaurant.longitude },
          },
        ]
      : []),
    {
      id: "customer",
      kind: "customer",
      label: "Delivery address",
      location: order.delivery_location,
    },
    ...(position
      ? [
          {
            id: "rider",
            kind: "rider" as const,
            label: "Your rider",
            location: { lat: position.lat, lng: position.lng },
            isOld: !isCurrent,
          },
        ]
      : []),
  ];

  return (
    <Card aria-labelledby="tracking-title" className="md:col-span-2">
      <CardHeader>
        <CardTitle id="tracking-title">Rider</CardTitle>
        <div role="status" aria-label="Live connection">
          <StatusIndicator tone={connection.tone}>{connection.label}</StatusIndicator>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        <div role="status" aria-label="Rider">
          <StatusIndicator tone={dispatch.tone}>{dispatch.label}</StatusIndicator>
          {order.rider_id && (
            <p className="mt-1 text-sm text-muted-foreground">
              Rider {shortId(order.rider_id)}
            </p>
          )}
          {isMoving && (
            <p className="mt-1 text-sm">
              {position
                ? `${isCurrent ? "Position" : "Last known position"} from ${formatDateTime(position.recorded_at)}`
                : "The position of your rider is not known yet."}
            </p>
          )}
          {!order.rider_id && isActive(order) && (
            <p className="mt-1 text-sm text-muted-foreground">
              The rider appears on the map as soon as one has accepted your order.
            </p>
          )}
        </div>
        {isMoving && status === "live" && state?.rider_online === false && (
          <Notice tone="warning">
            Your rider has not sent a position for a while. The order is still with them.
          </Notice>
        )}
        {isActive(order) && status === "reconnecting" && (
          <Notice tone="warning">
            The live connection was interrupted. We are connecting again.
          </Notice>
        )}
        {isActive(order) && status === "unavailable" && (
          <Notice tone="warning">
            Live tracking does not work at the moment. The state of your order is still
            updated every few seconds, but the position is not.
          </Notice>
        )}
        <MapPanel
          label="Map of your delivery"
          points={points}
          line={
            position && restaurant
              ? [
                  position,
                  order.status === "PICKED_UP"
                    ? order.delivery_location
                    : { lat: restaurant.latitude, lng: restaurant.longitude },
                ]
              : null
          }
        />
      </CardContent>
    </Card>
  );
}
