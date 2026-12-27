import { StatusIndicator } from "@/components/common/StatusIndicator";
import { Fact, FactList } from "@/components/common/FactList";
import { TimeAgo } from "@/components/common/TimeAgo";
import { formatLocation } from "@/components/map/mapPoints";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { MAX_ORDERS_ON_MAP } from "@/features/operations/fleetPoints";
import { describePresence } from "@/features/operations/operationsTexts";
import { OrderLinks } from "@/features/operations/OrderLinks";
import {
  Answer,
  CapacityMeter,
  FreshnessBar,
  OperationsPage,
} from "@/features/operations/parts";
import { operationsSections } from "@/features/operations/sections";
import {
  useFleetState,
  useFreshness,
  useOperationsOrders,
} from "@/features/operations/useOperations";
import { CARRIED_STATUSES } from "@/features/orders/orderStatus";
import type { FleetRider, OperationsOrder } from "@/types/operations";

/**
 * One rider. Presence and load are shown separately: an offline rider can still carry orders, and
 * an online one can be full.
 */
function RiderCard({
  rider,
  orders,
  isStale,
}: {
  rider: FleetRider;
  /** Orders the rider carries, or undefined while they are loading. */
  orders: OperationsOrder[] | undefined;
  isStale: boolean;
}) {
  const { tone, label } = describePresence(rider, isStale);
  const titleId = `rider-${rider.id}`;
  return (
    <li>
      <Card aria-labelledby={titleId} className="h-full">
        <CardHeader>
          <CardTitle id={titleId}>{rider.name}</CardTitle>
          <StatusIndicator tone={tone}>{label}</StatusIndicator>
        </CardHeader>
        <CardContent>
          <CapacityMeter used={rider.active_orders} capacity={rider.capacity} />
          <FactList className="mt-2">
            <Fact name="Carries">
              {orders ? <OrderLinks orders={orders} /> : "Loading"}
            </Fact>
            <Fact name="Open offers">{rider.open_offers}</Fact>
            <Fact name="Last location">
              {rider.last_seen_at ? (
                <TimeAgo at={rider.last_seen_at} />
              ) : rider.is_online === null ? (
                "Unknown"
              ) : (
                "Never sent"
              )}
            </Fact>
            <Fact name="Position">
              {rider.location ? (
                <span className="tabular-nums">{formatLocation(rider.location)}</span>
              ) : (
                "Unknown"
              )}
            </Fact>
          </FactList>
        </CardContent>
      </Card>
    </li>
  );
}

/** The riders, side by side if there is room. */
function RidersContent() {
  const fleet = useFleetState();
  const carried = useOperationsOrders(
    { statuses: CARRIED_STATUSES, dispatchStatuses: ["ASSIGNED"] },
    { cursor: null, limit: MAX_ORDERS_ON_MAP },
  );
  const freshness = useFreshness([fleet, carried]);
  if (!fleet.data) {
    return (
      <Card>
        <Answer query={fleet} what="the riders" lines={6}>
          {() => null}
        </Answer>
      </Card>
    );
  }
  const { riders, online_timeout_seconds, is_presence_known } = fleet.data;
  return (
    <>
      <FreshnessBar freshness={freshness} />
      <ul className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        {riders.map((rider) => (
          <RiderCard
            key={rider.id}
            rider={rider}
            orders={carried.data?.orders.filter(({ rider_id }) => rider_id === rider.id)}
            isStale={freshness.isStale}
          />
        ))}
      </ul>
      <p className="mt-4 max-w-prose text-sm text-muted-foreground">
        {is_presence_known
          ? `A rider is online if a location arrived within the last ${online_timeout_seconds} seconds.`
          : "Redis does not answer at the moment. It stores the locations, so nobody knows who is online."}{" "}
        The orders come from PostgreSQL and are counted with every request.
      </p>
    </>
  );
}

/** Page with all riders of the demo. */
export function OperationsRidersPage() {
  const { title, description } = operationsSections.riders;
  return (
    <OperationsPage title={title} description={description} guide="riders">
      <RidersContent />
    </OperationsPage>
  );
}
