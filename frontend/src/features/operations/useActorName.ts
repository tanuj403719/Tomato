import { useActiveDemo } from "@/features/session/DemoSessionContext";
import { shortId } from "@/lib/format";

/**
 * Returns a function that finds the name of a customer, a restaurant or a rider.
 *
 * Orders, offers and events only contain IDs. The names of everybody are part of the demo session,
 * so no request is needed.
 */
export function useActorName(): (id: string) => string {
  const { customers, restaurants, riders } = useActiveDemo();
  const names = new Map(
    [...customers, ...restaurants, ...riders].map(({ id, name }) => [id, name]),
  );
  return (id) => names.get(id) ?? shortId(id);
}
