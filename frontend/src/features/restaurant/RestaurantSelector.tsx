import { awaitsAcceptance, isActive } from "@/features/orders/orderStatus";
import { useOrders } from "@/features/orders/useOrders";
import { countOf } from "@/features/operations/operationsTexts";
import { BOARD_STATUSES } from "@/features/restaurant/board";
import type { NamedActor } from "@/features/session/actor";
import { ActorOption, ActorSelector } from "@/features/session/ActorSelector";
import { useSecondsLeft } from "@/hooks/useSecondsLeft";
import { formatCountdown } from "@/lib/format";

/** Says what a restaurant has to do, so that no deadline is missed while another one is open. */
function RestaurantFacts({ restaurant }: { restaurant: NamedActor }) {
  // The same question as on the board. The store answers both with one request.
  const { orders } = useOrders(restaurant, { statuses: BOARD_STATUSES, poll: "always" });
  const waiting = orders?.filter(awaitsAcceptance) ?? [];
  const deadlines = waiting.flatMap(
    ({ acceptance_deadline }) => acceptance_deadline ?? [],
  );
  // Dates of the backend all have the same format, so the smallest text is the earliest date.
  const secondsLeft = useSecondsLeft(deadlines.sort()[0] ?? null);
  return (
    <>
      <span className="block text-sm text-muted-foreground">
        {orders ? countOf(orders.filter(isActive).length, "active order") : "Checking"}
      </span>
      {waiting.length > 0 && (
        <span className="block text-sm font-semibold text-primary tabular-nums">
          {waiting.length} to accept
          {secondsLeft !== null &&
            secondsLeft > 0 &&
            `, ${formatCountdown(secondsLeft)} left`}
        </span>
      )}
    </>
  );
}

interface RestaurantSelectorProps {
  restaurants: NamedActor[];
  selectedId: string;
  onSelect: (index: number) => void;
}

/** Chooses which of the three restaurants the visitor plays. */
export function RestaurantSelector({
  restaurants,
  selectedId,
  onSelect,
}: RestaurantSelectorProps) {
  return (
    <ActorSelector label="Restaurant">
      {restaurants.map((restaurant, index) => (
        <ActorOption
          key={restaurant.id}
          name={restaurant.name}
          isSelected={restaurant.id === selectedId}
          onSelect={() => onSelect(index)}
        >
          <RestaurantFacts restaurant={restaurant} />
        </ActorOption>
      ))}
    </ActorSelector>
  );
}
