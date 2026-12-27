import { useQuery } from "@tanstack/react-query";
import { getRestaurants } from "@/api/demo";
import type { ApiError } from "@/api/errors";
import { ACTOR_KEY } from "@/features/session/actor";
import { useActiveDemo } from "@/features/session/DemoSessionContext";
import type { Restaurant } from "@/types/api";

/** Reads the restaurants of the current session. They do not change, so once is enough. */
export function useRestaurants() {
  const { sessionId } = useActiveDemo();
  return useQuery<Restaurant[], ApiError>({
    queryKey: [ACTOR_KEY, sessionId, "restaurants"],
    queryFn: ({ signal }) => getRestaurants(signal),
    staleTime: Infinity,
  });
}
