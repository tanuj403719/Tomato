import { QueryClient } from "@tanstack/react-query";
import { ApiError } from "@/api/errors";

/** How often a failed reading request is repeated before the error is shown. */
const MAX_RETRIES = 2;

/**
 * Decides whether a failed query is tried again.
 *
 * @param failureCount - How often it has failed before, starting with 0.
 * @param error - The reason of the last failure.
 * @returns True only for temporary problems. Asking again does not turn a 404 into a 200.
 */
export function shouldRetry(failureCount: number, error: Error): boolean {
  return error instanceof ApiError && error.isTemporary && failureCount < MAX_RETRIES;
}

/**
 * Creates the store in which TanStack Query keeps the answers of the server.
 *
 * It is a function, so every test can start with an empty store.
 */
export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        // For one second, an answer counts as fresh: components that appear together share it.
        // Later, a page that opens shows the stored answer and asks for a new one at once. With
        // a longer time, it could show an old state until the next regular question.
        staleTime: 1_000,
        // An answer that no component uses is deleted after 5 minutes. Until then, going back
        // to a page shows it at once.
        gcTime: 5 * 60_000,
        retry: shouldRetry,
        // Send requests even if the browser believes to be offline. The backend can be on this
        // computer or in the local network, which works without internet.
        networkMode: "always",
      },
      mutations: {
        // Never repeat a change by itself. After a timeout, we do not know whether the server
        // did the work, and a second POST could do it twice.
        retry: false,
        networkMode: "always",
      },
    },
  });
}
