import type { ApiError } from "@/api/errors";
import type { HealthResponse } from "@/types/api";

/**
 * Everything the website can know about the backend. Exactly one of four cases:
 *
 * - `checking`: the first answer is still on its way.
 * - `healthy`: the API answered, and PostgreSQL and Redis are up.
 * - `unhealthy`: the API answered, but at least one of them is down.
 * - `unreachable`: no usable answer. The state of PostgreSQL and Redis is then UNKNOWN, not down:
 *   only the API can check them.
 *
 * TypeScript calls this a discriminated union. After `if (health.state === "healthy")`, it knows
 * that `dependencies` exists. In the case `unreachable`, using it is a compile error, so nobody
 * can show old values by mistake.
 */
export type HealthState =
  | { state: "checking" }
  | { state: "healthy" | "unhealthy"; dependencies: HealthResponse["dependencies"] }
  | { state: "unreachable"; reason: string };

/** The parts of a query result that decide about the state. */
interface HealthQuery {
  data: HealthResponse | undefined;
  error: ApiError | null;
}

/**
 * Translates the result of the health query.
 *
 * The error is checked first on purpose. After a failed repetition, TanStack Query still keeps the
 * last good answer in `data`. Showing it would mean "healthy" while the backend is down.
 */
export function toHealthState({ data, error }: HealthQuery): HealthState {
  if (error) return { state: "unreachable", reason: error.message };
  if (!data) return { state: "checking" };
  return { state: data.status, dependencies: data.dependencies };
}
