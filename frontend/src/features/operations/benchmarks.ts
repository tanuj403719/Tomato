import data from "@/features/operations/benchmarks.json";

/*
 * Results of earlier load tests. The file benchmarks.json is written by a program:
 *
 *     uv run python -m load_testing.website
 *
 * It copies them from reports/final_benchmark_results.json, and a test of the backend compares both.
 * Never change it by hand. Nothing in it is live.
 */

/** How long something took: 50, 95 or 99 of 100 values were at most this long. In milliseconds. */
export interface Percentiles {
  count: number;
  p50: number;
  p95: number;
  p99: number;
}

/** What was planned, and what the system has really done, per second. */
export interface BenchmarkStep {
  name: string;
  seconds: number;
  /** Simulated riders who send a location every 5 seconds. */
  riders: number;
  /** Simulated customers who follow a delivery at the same time. */
  streams: number;
  orders_per_second: { planned: number; created: number };
  locations_per_second: { planned: number; stored: number };
  requests: {
    attempted: number;
    /** Refused because of a rule, for example the second acceptance of an order. */
    refused_on_purpose: number;
    /** Everything else that was not successful. */
    failed: number;
  };
  /** Method and path, with the durations as the simulated clients have measured them. */
  endpoints: Record<string, Percentiles>;
}

/** A test, which consists of one or more steps. */
export interface BenchmarkRun {
  id: string;
  title: string;
  started_at: string;
  api_processes: number;
  dispatch_workers: number;
  offers_at_once: number;
  /** Why the test ended early, or empty. */
  stopped_because: string[];
  /** Broken business rules, for example two riders for one order. */
  rule_violations: number;
  steps: BenchmarkStep[];
  /** Durations of the whole test, read from the database afterwards. */
  dispatch: Record<
    "ready_to_published" | "ready_to_first_offer" | "ready_to_assigned",
    Percentiles
  >;
}

/** All results, and the computer on which they were measured. */
export interface Benchmarks {
  source: string;
  report: string;
  machine: Record<
    "processor" | "cores" | "memory_gib" | "system" | "python" | "low_power_mode",
    string
  >;
  runs: BenchmarkRun[];
}

// The endpoints differ from step to step, so TypeScript would describe every step separately.
export const benchmarks = data as unknown as Benchmarks;
