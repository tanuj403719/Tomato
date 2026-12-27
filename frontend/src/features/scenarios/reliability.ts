import data from "@/features/scenarios/reliability.json";

/*
 * Results of the failure tests. The file reliability.json is written by a program:
 *
 *     uv run python -m load_testing.website
 *
 * It copies them from reports/final_benchmark_results.json, and a test of the backend compares
 * both. Never change it by hand. Nothing in it is live.
 */

/** What happened when a server was killed while people used the system. */
export interface OutageResult {
  /** How long the server was gone. */
  outage_seconds: number;
  /** Time from its return until the API was healthy again. */
  seconds_until_healthy: number;
  /** Time from its return until no old work was waiting any more. */
  seconds_until_no_backlog: number;
  /** New orders that arrived during the outage. */
  orders: { attempted: number; worked: number };
  /** Broken business rules, for example two riders for one order. */
  rule_violations: number;
}

/** What happened when a program was killed at an exact point of its work. */
export interface CrashResult {
  /** Time from the start of a new program until the work was continued. */
  seconds_until_recovered: number;
  /** Messages about the order in the Redis Stream. */
  messages_in_redis: number;
  /** Searches for a rider in PostgreSQL. More than one would be a mistake. */
  dispatch_jobs: number;
  is_delivered: boolean;
  rule_violations: number;
}

/** All results, with the times of the tests. */
export interface Reliability {
  source: string;
  report: string;
  machine: Record<
    "processor" | "cores" | "memory_gib" | "system" | "python" | "low_power_mode",
    string
  >;
  outages: {
    tested_at: string;
    results: Record<"redis_killed" | "postgres_killed", OutageResult>;
  };
  crashes: {
    tested_at: string;
    /** How long a program could keep its work to itself in this test. */
    lease_seconds: number;
    /** After this time, an event without a search counted as lost in this test. */
    reconcile_seconds: number;
    results: Record<
      | "publisher_before_sending"
      | "publisher_after_sending"
      | "worker_before_confirming"
      | "worker_during_search"
      | "message_lost",
      CrashResult
    >;
  };
}

export const reliability: Reliability = data;
