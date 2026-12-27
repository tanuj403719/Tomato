import type { MapPoint } from "@/components/map/mapPoints";
import { ACTIVE_STATUSES, ORDER_STATUS } from "@/features/orders/orderStatus";
import { countOf, describePresence } from "@/features/operations/operationsTexts";
import { useFleetState, useOperationsOrders } from "@/features/operations/useOperations";
import { useRestaurants } from "@/features/session/useRestaurants";
import { shortId } from "@/lib/format";
import type { Restaurant } from "@/types/api";
import type { FleetRider, OperationsOrder } from "@/types/operations";

/** Most open orders on the map. The backend sends at most 50 at once. */
export const MAX_ORDERS_ON_MAP = 50;

/** Everything that is needed to draw the fleet. */
interface FleetPointsInput {
  riders: FleetRider[];
  /** Only open orders. There is nothing to see on a map about an order that has arrived. */
  orders: OperationsOrder[];
  restaurants: Restaurant[];
  /** Finds the name of a customer. */
  nameOf: (id: string) => string;
  /** True if the last answer of the backend is old. Then no position counts as confirmed. */
  isStale: boolean;
}

/**
 * Collects orders that go to exactly the same place. A customer often orders several times, and
 * markers that lie on top of each other would hide all of them except one.
 *
 * @returns One group for each place, in the sequence of the orders.
 */
export function groupByPlace(orders: OperationsOrder[]): OperationsOrder[][] {
  const groups = new Map<string, OperationsOrder[]>();
  for (const order of orders) {
    const { lat, lng } = order.delivery_location;
    const place = `${lat} ${lng}`;
    groups.set(place, [...(groups.get(place) ?? []), order]);
  }
  return [...groups.values()];
}

/**
 * Turns the answers of the backend into places on the map.
 *
 * A rider without a stored location is left out. We do not know where they are, and there is no
 * place on the map for "nobody knows".
 */
export function createFleetPoints({
  riders,
  orders,
  restaurants,
  nameOf,
  isStale,
}: FleetPointsInput): MapPoint[] {
  return [
    ...restaurants.map((restaurant): MapPoint => ({
      id: restaurant.id,
      kind: "restaurant",
      label: restaurant.name,
      location: { lat: restaurant.latitude, lng: restaurant.longitude },
    })),
    ...groupByPlace(orders).map((group): MapPoint => ({
      // The marker of several orders is named after the first of them.
      id: group[0]!.id,
      kind: "customer",
      label: nameOf(group[0]!.customer_id),
      detail: group
        .map(
          ({ id, status }) =>
            `${shortId(id)} ${ORDER_STATUS[status].label.toLowerCase()}`,
        )
        .join(", "),
      location: group[0]!.delivery_location,
      count: group.length > 1 ? group.length : undefined,
    })),
    ...riders.flatMap((rider): MapPoint[] => {
      if (!rider.location) return [];
      const facts = [
        describePresence(rider, isStale).label,
        `${rider.active_orders} of ${countOf(rider.capacity, "order")}`,
        rider.open_offers > 0 && countOf(rider.open_offers, "open offer"),
      ];
      return [
        {
          id: rider.id,
          kind: "rider",
          label: rider.name,
          detail: facts.filter(Boolean).join(", "),
          location: rider.location,
          isOld: isStale || !rider.is_online,
          count: rider.active_orders,
          hasRing: rider.open_offers > 0,
        },
      ];
    }),
  ];
}

/** Reads everything for the map. The overview and the map page share the same answers. */
export function useFleetMap() {
  return {
    fleet: useFleetState(),
    activeOrders: useOperationsOrders(
      { statuses: ACTIVE_STATUSES, dispatchStatuses: [] },
      { cursor: null, limit: MAX_ORDERS_ON_MAP },
    ),
    restaurants: useRestaurants(),
  };
}
