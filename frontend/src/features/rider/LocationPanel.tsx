import { Pause, Play } from "lucide-react";
import { useEffect } from "react";
import { Notice } from "@/components/common/Notice";
import { StatusIndicator } from "@/components/common/StatusIndicator";
import { MapPanel } from "@/components/map/MapPanel";
import type { MapPoint } from "@/components/map/mapPoints";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { config } from "@/config";
import { CARRIED_STATUSES } from "@/features/orders/orderStatus";
import { useOrders } from "@/features/orders/useOrders";
import { useSimulation } from "@/features/rider/simulation/FleetContext";
import type { RiderSimulator } from "@/features/rider/simulation/RiderSimulator";
import type { RiderActor } from "@/features/session/actor";
import { formatDateTime, shortId } from "@/lib/format";
import type { Restaurant, RiderStatus } from "@/types/api";

const BUTTON_TEXTS = {
  idle: "Start sending locations",
  running: "Pause",
  paused: "Continue",
};

interface LocationPanelProps {
  rider: RiderActor;
  simulator: RiderSimulator;
  /** What the backend knows, or undefined while it is loading. */
  status: RiderStatus | undefined;
  restaurants: Restaurant[];
}

/** Map and controls of the simulated phone of one rider. */
export function LocationPanel({
  rider,
  simulator,
  status,
  restaurants,
}: LocationPanelProps) {
  const simulation = useSimulation(simulator);
  // The same request as in `DeliveriesPanel`. The store answers both with one.
  const { orders = [] } = useOrders(rider, {
    statuses: CARRIED_STATUSES,
    poll: "always",
  });

  // After a reload, the rider continues where the backend has seen them last.
  const known = status?.location;
  useEffect(() => {
    if (known) simulator.adopt(known);
  }, [simulator, known]);

  const isRunning = simulation.status === "running";
  const seconds = config.riderLocationIntervalMs / 1000;
  const lastSeenAt = simulation.confirmed?.recorded_at ?? status?.last_seen_at;
  const points: MapPoint[] = [
    ...restaurants.map((restaurant): MapPoint => ({
      id: restaurant.id,
      kind: "restaurant",
      label: restaurant.name,
      location: { lat: restaurant.latitude, lng: restaurant.longitude },
    })),
    ...orders.map((order): MapPoint => ({
      id: order.id,
      kind: "customer",
      label: `Customer of ${shortId(order.id)}`,
      location: order.delivery_location,
    })),
    {
      id: rider.id,
      kind: "rider",
      label: rider.name,
      location: simulation.position,
      isOld: !isRunning,
    },
  ];

  return (
    <Card aria-labelledby="location-title">
      <CardHeader>
        <CardTitle id="location-title">Location</CardTitle>
        <Badge>Simulated</Badge>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="flex flex-wrap items-center gap-x-5 gap-y-3">
          <Button
            variant={isRunning ? "outline" : "primary"}
            onClick={() => (isRunning ? simulator.pause() : simulator.start())}
          >
            {isRunning ? <Pause aria-hidden="true" /> : <Play aria-hidden="true" />}
            {BUTTON_TEXTS[simulation.status]}
          </Button>
        </div>
        <div
          role="group"
          aria-label="Ride to a restaurant"
          className="flex flex-wrap items-center gap-2"
        >
          <span aria-hidden="true" className="text-sm text-muted-foreground">
            Ride to
          </span>
          {restaurants.map(({ id, name, latitude, longitude }) => (
            <Button
              key={id}
              variant="outline"
              size="sm"
              onClick={() =>
                simulator.rideTo({
                  label: name,
                  location: { lat: latitude, lng: longitude },
                })
              }
            >
              {name}
            </Button>
          ))}
        </div>
        <div className="text-sm">
          <StatusIndicator tone={isRunning ? "ok" : "unknown"}>
            {isRunning
              ? simulation.destination
                ? `Riding to ${simulation.destination.label}`
                : "Sending the same place"
              : "Not sending"}
          </StatusIndicator>
          <p className="mt-1 text-muted-foreground">
            {lastSeenAt
              ? `Last location confirmed by the server: ${formatDateTime(lastSeenAt)}`
              : "The server has not received a location yet."}
          </p>
        </div>
        {simulation.problem && (
          <Notice tone="warning">
            The last location was not confirmed. {simulation.problem}
            {isRunning && " It is sent again by itself."}
          </Notice>
        )}
        {!isRunning && status?.is_online && (
          <Notice tone="unknown">
            Dispatch still sees this rider as online. That changes 60 seconds after the
            last location.
          </Notice>
        )}
        <MapPanel
          label={`Map of ${rider.name}`}
          points={points}
          line={
            simulation.destination && [
              simulation.position,
              simulation.destination.location,
            ]
          }
          onPick={(location) => simulator.jumpTo(location)}
        />
        <p className="text-sm text-muted-foreground">
          These are demo positions, not your real location. Click on the map to put the
          rider somewhere else. A position is sent about every {seconds} seconds while
          this website is open. Browsers slow down hidden tabs, so keep this one visible.
        </p>
      </CardContent>
    </Card>
  );
}
