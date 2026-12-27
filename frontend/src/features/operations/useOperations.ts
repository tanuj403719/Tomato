import {
  keepPreviousData,
  skipToken,
  useQuery,
  useQueryClient,
  type UseQueryResult,
} from "@tanstack/react-query";
import { useState } from "react";
import { ApiError } from "@/api/errors";
import {
  getDispatchTimings,
  getFleet,
  getOrderTrace,
  getOverview,
  getWorkers,
  listActivity,
  listOperationsOrders,
  type ActivityFilter,
  type OrderFilter,
  type PageRequest,
} from "@/api/operations";
import { canChange } from "@/features/orders/orderStatus";
import { ACTOR_KEY, SESSION_KEY } from "@/features/session/actor";
import { useDemoSession } from "@/features/session/DemoSessionContext";
import { useNow } from "@/hooks/useNow";
import type {
  ActivityPage,
  DispatchTimings,
  FleetState,
  OperationsOrderPage,
  OperationsOverview,
  OrderTrace,
  WorkersState,
} from "@/types/operations";

/**
 * Pauses between two questions, in milliseconds.
 *
 * Why polling and not Server-Sent Events? The live connection of the backend follows ONE order. A
 * page with 50 orders would need 50 of them, and each holds a connection open. Asking for all of
 * them every five seconds is one small request. Nothing here needs to be faster: riders also send
 * their location every five seconds.
 */
export const POLL_MS = { live: 5_000, workers: 10_000, timings: 15_000 } as const;

/** What the hook below needs to know. */
interface OwnQueryOptions<T> {
  /** Name of the answer, unique within the control center. */
  name: readonly unknown[];
  read: (sessionId: string, signal: AbortSignal) => Promise<T>;
  pollMs: number;
  /** Tells whether the answer can still change. By default it always can. */
  canChange?: (answer: T) => boolean;
  /** Keeps showing the last answer while another page or filter is loading. */
  keepsPrevious?: boolean;
}

/**
 * Reads something about the visitor's own demonstration, again and again.
 *
 * - The session is part of the name. So answers of another session can never be shown, and
 *   `DemoSessionProvider` deletes them when the session changes.
 * - TanStack Query asks only while the browser tab is visible, and never starts a second question
 *   while the first one is running. Components that need the same answer share it.
 * - Without a session, it asks nothing.
 */
function useOwnQuery<T>({
  name,
  read,
  pollMs,
  canChange = () => true,
  keepsPrevious = false,
}: OwnQueryOptions<T>): UseQueryResult<T, ApiError> {
  const queryClient = useQueryClient();
  const { demo } = useDemoSession();
  const sessionId = demo.status === "active" ? demo.sessionId : null;
  return useQuery<T, ApiError>({
    queryKey: [ACTOR_KEY, sessionId, "operations", ...name],
    queryFn: sessionId
      ? async ({ signal }) => {
          try {
            return await read(sessionId, signal);
          } catch (error) {
            // 401: the session has ended. 404: perhaps the page shows an order of the session
            // before. Asking for the session again lets the whole website notice it.
            if (error instanceof ApiError && [401, 404].includes(error.status ?? 0)) {
              void queryClient.invalidateQueries({ queryKey: SESSION_KEY });
            }
            throw error;
          }
        }
      : skipToken,
    refetchInterval: ({ state }) => {
      // Something that does not exist will not exist in five seconds either.
      if (state.error?.status === 404) return false;
      return state.data === undefined || canChange(state.data) ? pollMs : false;
    },
    // The next round is the repetition.
    retry: false,
    // Only while leafing within one session: `RequireDemo` starts the page anew for another one.
    placeholderData: keepsPrevious ? keepPreviousData : undefined,
  });
}

/** Reads the most important numbers. */
export function useOverview() {
  return useOwnQuery<OperationsOverview>({
    name: ["overview"],
    read: getOverview,
    pollMs: POLL_MS.live,
  });
}

/** Reads all riders with position, presence and load. */
export function useFleetState() {
  return useOwnQuery<FleetState>({
    name: ["riders"],
    read: getFleet,
    pollMs: POLL_MS.live,
  });
}

/** Reads one page of the orders that match the filter. */
export function useOperationsOrders(filter: OrderFilter, page: PageRequest) {
  return useOwnQuery<OperationsOrderPage>({
    name: ["orders", filter, page],
    read: (sessionId, signal) => listOperationsOrders(sessionId, filter, page, signal),
    pollMs: POLL_MS.live,
    keepsPrevious: true,
  });
}

/** Reads one order with its whole history, until nothing can happen to it any more. */
export function useOrderTrace(orderId: string) {
  return useOwnQuery<OrderTrace>({
    name: ["order", orderId],
    read: (sessionId, signal) => getOrderTrace(sessionId, orderId, signal),
    pollMs: POLL_MS.live,
    canChange: ({ order }) => canChange(order),
  });
}

/** Reads one page of the timeline. */
export function useActivity(filter: ActivityFilter, page: PageRequest) {
  return useOwnQuery<ActivityPage>({
    name: ["activity", filter, page],
    read: (sessionId, signal) => listActivity(sessionId, filter, page, signal),
    pollMs: POLL_MS.live,
    keepsPrevious: true,
  });
}

/** Reads how long the steps of the visitor's own orders took. */
export function useDispatchTimings() {
  return useOwnQuery<DispatchTimings>({
    name: ["timings"],
    read: getDispatchTimings,
    pollMs: POLL_MS.timings,
  });
}

/** Reads whether the background workers work. Can be used on every page, also without a demo. */
export function useWorkers() {
  return useOwnQuery<WorkersState>({
    name: ["workers"],
    read: getWorkers,
    pollMs: POLL_MS.workers,
  });
}

/** The parts of a query result that say how current it is. */
type QueryAge = Pick<
  UseQueryResult<unknown, ApiError>,
  "data" | "dataUpdatedAt" | "error" | "isFetching" | "refetch"
>;

/** How current the numbers on a page are. */
export interface Freshness {
  /** Time of the last successful answer by the clock of this computer. Null before the first. */
  updatedAt: number | null;
  /** Why the last question failed, or null. */
  error: ApiError | null;
  /** True if the numbers are still shown, but should not be trusted any more. */
  isStale: boolean;
  isFetching: boolean;
  refresh: () => void;
}

/**
 * Judges how current a page is that needs several answers. The oldest one decides.
 *
 * @param queries - Results of the hooks above.
 * @param pollMs - Pause between two questions. Three missing answers in a row make it stale, even
 *   if there is no error yet: a server that hangs does not report anything.
 */
export function useFreshness(
  queries: QueryAge[],
  pollMs: number = POLL_MS.live,
): Freshness {
  const now = useNow(pollMs);
  const answered = queries.filter(({ data }) => data !== undefined);
  const updatedAt = answered.length
    ? Math.min(...answered.map(({ dataUpdatedAt }) => dataUpdatedAt))
    : null;
  const error = queries.find((query) => query.error)?.error ?? null;
  return {
    updatedAt,
    error,
    isStale: updatedAt !== null && (error !== null || now - updatedAt > 3 * pollMs),
    isFetching: queries.some(({ isFetching }) => isFetching),
    // Several quick clicks share the question that is already running.
    refresh: () =>
      queries.forEach(({ refetch }) => void refetch({ cancelRefetch: false })),
  };
}

/** What `useCursorPages` returns. */
export interface CursorPages {
  /** Bookmark of the current page, or null on the first one. */
  cursor: string | null;
  /** Number of the current page, beginning with 1. */
  pageNumber: number;
  /** Goes to the page that begins at a bookmark. */
  goOlder: (cursor: string) => void;
  goNewer: () => void;
}

/**
 * Leafs through a list with bookmarks.
 *
 * A bookmark names a place in the list and not a number of entries. If something new arrives on
 * the first page, the second one therefore stays the same and nothing is shown twice. The backend
 * only tells the next bookmark, so we remember the ones we have used, to be able to go back.
 *
 * @param filter - Text that identifies the filter. Another filter begins with its first page.
 */
export function useCursorPages(filter: string): CursorPages {
  const [visited, setVisited] = useState<{ filter: string; cursors: string[] }>({
    filter,
    cursors: [],
  });
  const cursors = visited.filter === filter ? visited.cursors : [];
  return {
    cursor: cursors.at(-1) ?? null,
    pageNumber: cursors.length + 1,
    goOlder: (cursor) => setVisited({ filter, cursors: [...cursors, cursor] }),
    goNewer: () => setVisited({ filter, cursors: cursors.slice(0, -1) }),
  };
}
