import { useActorName } from "@/features/operations/useActorName";

/** Returns a function that finds the name of the rider of an order, who may not exist yet. */
export function useRiderName(): (riderId: string | null) => string {
  const nameOf = useActorName();
  return (riderId) => (riderId ? nameOf(riderId) : "Nobody");
}
