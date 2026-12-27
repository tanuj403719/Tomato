import type { AxiosInstance } from "axios";
import { publicApiClient } from "@/api/client";
import { ApiError } from "@/api/errors";
import type { DependencyStatus, HealthResponse } from "@/types/api";

/** Checks that a value is one of the two states that the backend sends. */
function isDependencyStatus(value: unknown): value is DependencyStatus {
  return value === "up" || value === "down";
}

/**
 * Checks that a body really is a health report.
 *
 * This matters more than it seems. If a web server is set up wrongly, it answers /health with
 * our own index.html and status 200. Without this check, the website would show "healthy"
 * although nobody asked the backend.
 *
 * @param body - Content of the answer.
 */
function isHealthResponse(body: unknown): body is HealthResponse {
  if (typeof body !== "object" || body === null) return false;
  const { status, dependencies } = body as Partial<HealthResponse>;
  return (
    (status === "healthy" || status === "unhealthy") &&
    isDependencyStatus(dependencies?.postgres) &&
    isDependencyStatus(dependencies?.redis)
  );
}

/** Optional details of a health request. */
interface GetHealthOptions {
  /** Ends the request early, for example when the page is left. */
  signal?: AbortSignal;
  /** Other client, used by tests. */
  client?: AxiosInstance;
}

/**
 * Asks the backend for its state with `GET /health`.
 *
 * The backend answers 200 if PostgreSQL and Redis are up, and 503 if one is down. Both are
 * complete reports, so 503 is not an error here: the API was reached and told us what is wrong.
 *
 * @returns The report.
 * @throws ApiError if there is no answer, or if the answer is not a health report. A proxy, for
 *   example, sends its own 502 or 503 page if the backend is not running.
 */
export async function getHealth({
  signal,
  client = publicApiClient,
}: GetHealthOptions = {}): Promise<HealthResponse> {
  const { data, status } = await client.get<unknown>("/health", {
    signal,
    validateStatus: (code) => code === 200 || code === 503,
  });
  if (!isHealthResponse(data)) {
    throw new ApiError({
      kind: "unexpected",
      status,
      message: "Something answered, but it was not the Tomato Live API.",
    });
  }
  return data;
}
