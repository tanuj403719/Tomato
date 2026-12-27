import { useQuery } from "@tanstack/react-query";
import type { ApiError } from "@/api/errors";
import { getHealth } from "@/api/health";
import { config } from "@/config";
import { toHealthState, type HealthState } from "@/features/health/healthState";
import type { HealthResponse } from "@/types/api";

/** What `useHealth` returns. */
interface Health {
  health: HealthState;
  /** When the last check ended, successful or not. Null before the first one. */
  lastCheckedAt: Date | null;
  /** True while a check is running, also in the background. */
  isChecking: boolean;
  /** Checks at once, without waiting for the next round. */
  checkNow: () => void;
}

/**
 * Observes the state of the backend.
 *
 * Any number of components can use this hook at the same time. They share one query key, so
 * TanStack Query sends only one request for all of them.
 *
 * It checks regularly, but only while the browser tab is visible. Tabs in the background send
 * nothing, and check at once when somebody returns to them.
 */
export function useHealth(): Health {
  const query = useQuery<HealthResponse, ApiError>({
    // The name of the answer in the store. A query for one order would be ["orders", id].
    queryKey: ["health"],
    // TanStack Query aborts the signal if nobody needs the answer any more.
    queryFn: ({ signal }) => getHealth({ signal }),
    refetchInterval: config.healthPollIntervalMs,
    // The next round is the repetition. Extra attempts would only delay the bad news.
    retry: false,
    // Without internet, queries normally wait silently. Here, "unreachable" is the answer.
    networkMode: "always",
  });

  const lastCheckedAt = Math.max(query.dataUpdatedAt, query.errorUpdatedAt);
  return {
    health: toHealthState(query),
    lastCheckedAt: lastCheckedAt > 0 ? new Date(lastCheckedAt) : null,
    isChecking: query.isFetching,
    // Several quick clicks share the check that is already running.
    checkNow: () => void query.refetch({ cancelRefetch: false }),
  };
}
