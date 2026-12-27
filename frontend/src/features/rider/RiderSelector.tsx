import { StatusIndicator } from "@/components/common/StatusIndicator";
import { useSimulation } from "@/features/rider/simulation/FleetContext";
import type { RiderSimulator } from "@/features/rider/simulation/RiderSimulator";
import { useRiderOffers, useRiderStatus } from "@/features/rider/useRider";
import type { RiderActor } from "@/features/session/actor";
import { ActorOption, ActorSelector } from "@/features/session/ActorSelector";
import { shortId } from "@/lib/format";

/** A rider with the simulator that belongs to them. */
export interface SimulatedRider {
  rider: RiderActor;
  simulator: RiderSimulator;
}

/** One rider with the most important facts, as a button. */
function RiderOption({
  rider,
  simulator,
  isSelected,
  onSelect,
}: SimulatedRider & { isSelected: boolean; onSelect: () => void }) {
  const { data: status } = useRiderStatus(rider);
  const { data: offers = [] } = useRiderOffers(rider);
  const simulation = useSimulation(simulator);
  return (
    <ActorOption
      name={rider.name}
      note={shortId(rider.id)}
      isSelected={isSelected}
      onSelect={onSelect}
    >
      <StatusIndicator tone={!status ? "loading" : status.is_online ? "ok" : "unknown"}>
        {!status ? "Checking" : status.is_online ? "Online" : "Offline"}
      </StatusIndicator>
      <span className="block text-sm text-muted-foreground tabular-nums">
        {status?.active_orders ?? "–"} of {rider.capacity} orders
        {simulation.status === "running" && " · sending"}
      </span>
      {offers.length > 0 && (
        <span className="mt-1 block text-sm font-semibold text-primary">
          {offers.length === 1 ? "1 offer waiting" : `${offers.length} offers waiting`}
        </span>
      )}
    </ActorOption>
  );
}

interface RiderSelectorProps {
  riders: SimulatedRider[];
  selectedId: string;
  onSelect: (index: number) => void;
}

/**
 * Chooses whose phone is shown. The other riders continue: choosing changes only what is on the
 * screen.
 */
export function RiderSelector({ riders, selectedId, onSelect }: RiderSelectorProps) {
  return (
    <ActorSelector label="Rider">
      {riders.map(({ rider, simulator }, index) => (
        <RiderOption
          key={rider.id}
          rider={rider}
          simulator={simulator}
          isSelected={rider.id === selectedId}
          onSelect={() => onSelect(index)}
        />
      ))}
    </ActorSelector>
  );
}
