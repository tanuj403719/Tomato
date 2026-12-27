import { useState } from "react";
import { ErrorState } from "@/components/common/ErrorState";
import { LoadingState } from "@/components/common/LoadingState";
import { Notice } from "@/components/common/Notice";
import { Card } from "@/components/ui/card";
import { riderPortal } from "@/config/portals";
import { DeliveriesPanel } from "@/features/rider/DeliveriesPanel";
import { LocationPanel } from "@/features/rider/LocationPanel";
import { OffersPanel } from "@/features/rider/OffersPanel";
import { RiderSelector, type SimulatedRider } from "@/features/rider/RiderSelector";
import { useFleet } from "@/features/rider/simulation/FleetContext";
import { useRiderStatus } from "@/features/rider/useRider";
import { useActiveDemo } from "@/features/session/DemoSessionContext";
import { useChosenActor } from "@/features/session/useChosenActor";
import { useRestaurants } from "@/features/session/useRestaurants";
import { PortalLayout } from "@/layouts/PortalLayout";
import type { Restaurant } from "@/types/api";

/** The phone of one rider. */
function RiderPhone({
  rider,
  simulator,
  restaurants,
}: SimulatedRider & { restaurants: Restaurant[] }) {
  const { data: status, error } = useRiderStatus(rider);
  return (
    <div className="space-y-4">
      {error && (
        <Notice tone="warning">
          The state of {rider.name} may be out of date. {error.message}
        </Notice>
      )}
      <OffersPanel rider={rider} />
      <DeliveriesPanel
        rider={rider}
        status={status}
        restaurants={restaurants}
        onRide={(destination) => simulator.rideTo(destination)}
      />
      <LocationPanel
        rider={rider}
        simulator={simulator}
        status={status}
        restaurants={restaurants}
      />
    </div>
  );
}

/** The choice of the rider, and below it their phone. */
function LoadedRiderPage({ restaurants }: { restaurants: Restaurant[] }) {
  const { riders, location } = useActiveDemo();
  const fleet = useFleet();
  // The riders start in the middle between the restaurants, so they can work for all of them.
  const [simulated] = useState<SimulatedRider[]>(() =>
    riders.map((rider, index) => ({
      rider,
      simulator: fleet.get(rider, index, location),
    })),
  );
  const { number, choose } = useChosenActor(riders, "rider");
  const selected = simulated[number - 1]!;
  return (
    <div className="space-y-6">
      <RiderSelector
        riders={simulated}
        selectedId={selected.rider.id}
        onSelect={choose}
      />
      {/* The key gives every rider an own phone. No message or running request of one rider can
          appear on the phone of another. */}
      <RiderPhone key={selected.rider.id} {...selected} restaurants={restaurants} />
    </div>
  );
}

/** Loads the restaurants of the session first. */
function RiderPageContent() {
  const restaurants = useRestaurants();
  if (restaurants.data) return <LoadedRiderPage restaurants={restaurants.data} />;
  return (
    <Card>
      {restaurants.error ? (
        <ErrorState
          title="The riders could not be prepared"
          message={restaurants.error.message}
          onRetry={() => void restaurants.refetch()}
        />
      ) : (
        <LoadingState label="Preparing the riders" />
      )}
    </Card>
  );
}

/** Rider portal: three riders with simulated phones, in one column for real phones. */
export function RiderPage() {
  return (
    <PortalLayout portal={riderPortal} guide="rider" width="narrow">
      <RiderPageContent />
    </PortalLayout>
  );
}
