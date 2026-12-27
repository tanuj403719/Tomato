import { MousePointerClick } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { AcceptanceCountdown } from "@/features/orders/AcceptanceCountdown";
import { EmptyState } from "@/components/common/EmptyState";
import { Fact, FactList } from "@/components/common/FactList";
import { StatusIndicator } from "@/components/common/StatusIndicator";
import { TimeAgo } from "@/components/common/TimeAgo";
import { MapPanel } from "@/components/map/MapPanel";
import { formatLocation, type MapArea } from "@/components/map/mapPoints";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  awaitsAcceptance,
  describeDispatch,
  ORDER_STATUS,
  PAYMENT_STATUS,
} from "@/features/orders/orderStatus";
import {
  createFleetPoints,
  groupByPlace,
  MAX_ORDERS_ON_MAP,
  useFleetMap,
} from "@/features/operations/fleetPoints";
import { describePresence } from "@/features/operations/operationsTexts";
import {
  Answer,
  CapacityMeter,
  FreshnessBar,
  OperationsPage,
} from "@/features/operations/parts";
import { OrderLinks } from "@/features/operations/OrderLinks";
import { operationsOrderPath, operationsSections } from "@/features/operations/sections";
import { useFreshness } from "@/features/operations/useOperations";
import { useActorName } from "@/features/operations/useActorName";
import { useRiderName } from "@/features/operations/useRiderName";
import { formatDateTime, shortId } from "@/lib/format";
import type { Restaurant } from "@/types/api";
import type { FleetRider, FleetState, OperationsOrder } from "@/types/operations";

/** Everything the backend knows about a rider at this moment. */
function RiderDetails({
  rider,
  orders,
  isStale,
}: {
  rider: FleetRider;
  orders: OperationsOrder[];
  isStale: boolean;
}) {
  const { tone, label } = describePresence(rider, isStale);
  return (
    <>
      <CapacityMeter used={rider.active_orders} capacity={rider.capacity} />
      <FactList className="mt-2">
        <Fact name="Presence">
          <StatusIndicator tone={tone}>{label}</StatusIndicator>
        </Fact>
        <Fact name={rider.is_online && !isStale ? "Location from" : "Last location"}>
          {rider.last_seen_at ? <TimeAgo at={rider.last_seen_at} /> : "Never sent"}
        </Fact>
        {rider.location && (
          <Fact name="Position">
            <span className="tabular-nums">{formatLocation(rider.location)}</span>
          </Fact>
        )}
        <Fact name="Open offers">{rider.open_offers}</Fact>
        <Fact name="Carries">
          <OrderLinks orders={orders.filter(({ rider_id }) => rider_id === rider.id)} />
        </Fact>
      </FactList>
    </>
  );
}

/** The most important facts about an open order. */
function OrderDetails({ order }: { order: OperationsOrder }) {
  const nameOf = useActorName();
  const riderName = useRiderName();
  const states = [
    { name: "Food", ...ORDER_STATUS[order.status] },
    { name: "Payment", ...PAYMENT_STATUS[order.payment_status] },
    { name: "Dispatch", ...describeDispatch(order) },
  ];
  return (
    <li className="py-4 first:pt-0 last:pb-0">
      <h3 className="font-semibold">Order {shortId(order.id)}</h3>
      <FactList>
        <Fact name="Restaurant">{nameOf(order.restaurant_id)}</Fact>
        {states.map(({ name, tone, label }) => (
          <Fact key={name} name={name}>
            <StatusIndicator tone={tone}>{label}</StatusIndicator>
          </Fact>
        ))}
        <Fact name="Rider">{riderName(order.rider_id)}</Fact>
        <Fact name="Placed">{formatDateTime(order.created_at)}</Fact>
      </FactList>
      {awaitsAcceptance(order) && (
        <AcceptanceCountdown order={order} label="Time for the restaurant" />
      )}
      <Link
        to={operationsOrderPath(order.id)}
        className="mt-3 inline-block rounded-sm text-sm font-medium underline underline-offset-4"
      >
        Show the whole history <span className="sr-only">of {shortId(order.id)}</span>
      </Link>
    </li>
  );
}

/** Address of a restaurant, and what is going on there. */
function RestaurantDetails({
  restaurant,
  orders,
}: {
  restaurant: Restaurant;
  orders: OperationsOrder[];
}) {
  const own = orders.filter(({ restaurant_id }) => restaurant_id === restaurant.id);
  const waiting = own.filter(awaitsAcceptance);
  return (
    <FactList>
      <Fact name="Address">{restaurant.address}</Fact>
      <Fact name="Waiting for its decision">
        <OrderLinks orders={waiting} />
      </Fact>
      <Fact name="Other active orders">
        <OrderLinks orders={own.filter((order) => !awaitsAcceptance(order))} />
      </Fact>
    </FactList>
  );
}

/** Finds out what was chosen, and describes it. */
function Selection({
  selectedId,
  riders,
  orders,
  restaurants,
  isStale,
}: {
  selectedId: string | null;
  riders: FleetRider[];
  orders: OperationsOrder[];
  restaurants: Restaurant[];
  isStale: boolean;
}) {
  const nameOf = useActorName();
  const rider = riders.find(({ id }) => id === selectedId);
  // One marker can stand for several orders to the same address.
  const group = groupByPlace(orders).find((each) =>
    each.some(({ id }) => id === selectedId),
  );
  const restaurant = restaurants.find(({ id }) => id === selectedId);
  const title =
    rider?.name ??
    restaurant?.name ??
    (group ? nameOf(group[0]!.customer_id) : "Details");
  return (
    <Card aria-labelledby="selection-title">
      <CardHeader>
        <CardTitle id="selection-title">{title}</CardTitle>
      </CardHeader>
      {rider || group || restaurant ? (
        <CardContent>
          {rider && <RiderDetails rider={rider} orders={orders} isStale={isStale} />}
          {group && (
            <ul aria-label="Orders to this address" className="divide-y">
              {group.map((order) => (
                <OrderDetails key={order.id} order={order} />
              ))}
            </ul>
          )}
          {restaurant && <RestaurantDetails restaurant={restaurant} orders={orders} />}
        </CardContent>
      ) : (
        <EmptyState icon={MousePointerClick} title="Nothing selected">
          Choose a rider, a customer or a restaurant on the map or in the list below it.
        </EmptyState>
      )}
    </Card>
  );
}

/** Explains the signs on the map. */
function Legend() {
  return (
    <ul className="mt-4 space-y-1.5 border-t pt-4 text-sm text-muted-foreground">
      <li>
        <strong className="font-medium text-foreground">Number at a rider:</strong> orders
        they carry.{" "}
        <strong className="font-medium text-foreground">At a customer:</strong> active
        orders to the same address.
      </li>
      <li>
        <strong className="font-medium text-foreground">Red dashed ring:</strong> the
        rider has an open offer.
      </li>
      <li>
        <strong className="font-medium text-foreground">Pale marker:</strong> last known
        position. Nobody knows whether the rider is still there.
      </li>
    </ul>
  );
}

/** The map with everything around it. */
function LoadedFleetMap({
  fleet: { riders, search_radius_km, online_timeout_seconds },
  orders,
  hasMoreOrders,
  restaurants,
  isStale,
}: {
  fleet: FleetState;
  orders: OperationsOrder[];
  hasMoreOrders: boolean;
  restaurants: Restaurant[];
  isStale: boolean;
}) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [hasRadius, setHasRadius] = useState(false);
  const nameOf = useActorName();
  const areas = hasRadius
    ? restaurants.map(({ latitude, longitude }): MapArea => ({
        centre: { lat: latitude, lng: longitude },
        radiusKm: search_radius_km,
      }))
    : undefined;
  const missing = riders.filter(({ location }) => !location);

  return (
    <div className="grid items-start gap-6 xl:grid-cols-[minmax(0,1fr)_22rem]">
      <Card aria-labelledby="map-title">
        <CardHeader>
          <CardTitle id="map-title">Map</CardTitle>
          <label className="flex min-h-9 items-center gap-2.5 text-sm">
            <input
              type="checkbox"
              checked={hasRadius}
              onChange={(event) => setHasRadius(event.target.checked)}
              className="size-4.5 accent-foreground"
            />
            Show the search radius ({search_radius_km} km)
          </label>
        </CardHeader>
        <CardContent>
          {hasRadius && (
            <p className="mb-3 text-sm text-muted-foreground">
              Every restaurant has a circle. Dispatch looks for riders inside the one of
              the restaurant that has cooked the food. Being inside is not enough: a rider
              must also be online and have a free place. Riders who were not asked for an
              order yet come first.
            </p>
          )}
          <MapPanel
            label="Fleet map"
            mapClassName="h-80 sm:h-[28rem]"
            areas={areas}
            selectedId={selectedId}
            onSelect={setSelectedId}
            points={createFleetPoints({
              riders,
              orders,
              restaurants,
              nameOf,
              isStale,
            })}
          />
          {missing.length > 0 && (
            <p className="mt-3 text-sm">
              <span className="font-medium">Not on the map:</span>{" "}
              {missing
                .map(
                  (rider) => `${rider.name} (${describePresence(rider, isStale).label})`,
                )
                .join(", ")}
            </p>
          )}
          {hasMoreOrders && (
            <p className="mt-3 text-sm">
              Only the newest {MAX_ORDERS_ON_MAP} active orders are on the map.
            </p>
          )}
          <Legend />
        </CardContent>
      </Card>
      <div className="space-y-6">
        <Selection
          selectedId={selectedId}
          riders={riders}
          orders={orders}
          restaurants={restaurants}
          isStale={isStale}
        />
        <p className="px-1 text-sm text-muted-foreground">
          Riders send their location about every 5 seconds. After {online_timeout_seconds}{" "}
          seconds without one, they count as offline and get no offers.
        </p>
      </div>
    </div>
  );
}

/** Loads the riders and the open orders. */
function FleetMapContent() {
  const { fleet, activeOrders, restaurants } = useFleetMap();
  const freshness = useFreshness([fleet, activeOrders]);
  return (
    <>
      <FreshnessBar freshness={freshness} />
      {fleet.data ? (
        <LoadedFleetMap
          fleet={fleet.data}
          orders={activeOrders.data?.orders ?? []}
          hasMoreOrders={!!activeOrders.data?.next_cursor}
          restaurants={restaurants.data ?? []}
          isStale={freshness.isStale}
        />
      ) : (
        <Card>
          <Answer query={fleet} what="the riders" lines={8}>
            {() => null}
          </Answer>
        </Card>
      )}
    </>
  );
}

/** Page with the large map. */
export function FleetMapPage() {
  const { title, description } = operationsSections.map;
  return (
    <OperationsPage title={title} description={description} guide="map">
      <FleetMapContent />
    </OperationsPage>
  );
}
