import { cn } from "cn";
import { RefreshCw } from "lucide-react";
import { StatusIndicator, type StatusTone } from "@/components/common/StatusIndicator";
import { Button } from "@/components/ui/button";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import type { HealthState } from "@/features/health/healthState";
import { useHealth } from "@/features/health/useHealth";
import { WORKER_STATE, WORKERS } from "@/features/operations/operationsTexts";
import { useWorkers } from "@/features/operations/useOperations";
import { useDemoSession } from "@/features/session/DemoSessionContext";
import { formatTime } from "@/lib/format";
import type { WorkersState, WorkerSummary, WorkerType } from "@/types/operations";

/** One line of the panel. */
interface StatusRow {
  name: string;
  /** What this part is for. */
  purpose: string;
  tone: StatusTone;
  label: string;
}

/** Describes PostgreSQL or Redis. Without an answer of the API, their state is unknown. */
function describeDependency(
  health: HealthState,
  name: "postgres" | "redis",
): Pick<StatusRow, "tone" | "label"> {
  if (health.state === "checking") return { tone: "loading", label: "Checking" };
  if (health.state === "unreachable") return { tone: "unknown", label: "Unknown" };
  return health.dependencies[name] === "up"
    ? { tone: "ok", label: "Up" }
    : { tone: "down", label: "Down" };
}

/** Describes whether the API itself answers. That says nothing about its databases. */
function describeApi(health: HealthState): Pick<StatusRow, "tone" | "label"> {
  if (health.state === "checking") return { tone: "loading", label: "Checking" };
  if (health.state === "unreachable") return { tone: "down", label: "Unreachable" };
  return { tone: "ok", label: "Reachable" };
}

/** Describes one background program by its heartbeats. */
function describeWorker(type: WorkerType, worker: WorkerSummary | undefined): StatusRow {
  const { name, purpose } = WORKERS[type];
  if (!worker) return { name, purpose, tone: "unknown", label: "Unknown" };
  const { tone, label } = WORKER_STATE[worker.state];
  const isRunning = worker.state === "RUNNING" || worker.state === "DEGRADED";
  return {
    name,
    // As long as it runs, the purpose is more interesting than the time.
    purpose:
      isRunning || !worker.last_heartbeat_at
        ? purpose
        : `Last heartbeat at ${formatTime(worker.last_heartbeat_at)}`,
    tone,
    label,
  };
}

/** What is known about the workers. Undefined means that it cannot be asked without a demo. */
interface WorkersQuery {
  data: WorkersState | undefined;
  error: Error | null;
}

/** Creates the lines for the background programs. */
function createWorkerRows(query: WorkersQuery | undefined): StatusRow[] {
  if (!query) {
    return [
      {
        name: "Background workers",
        purpose: "Send events, search for riders",
        // The health endpoint knows nothing about them. "OK" would be made up.
        tone: "unknown",
        label: "Not reported",
      },
    ];
  }
  const types = Object.keys(WORKERS) as WorkerType[];
  // After an error, the last answer may be wrong. "Running" would then be made up as well.
  const workers = query.error ? undefined : query.data?.workers;
  if (!workers && !query.error) {
    return types.map((type) => ({
      ...WORKERS[type],
      tone: "loading",
      label: "Checking",
    }));
  }
  return types.map((type) =>
    describeWorker(
      type,
      workers?.find((worker) => worker.type === type),
    ),
  );
}

/** Creates the lines of the panel from the last answers. */
function createRows(health: HealthState, workers: WorkersQuery | undefined): StatusRow[] {
  return [
    { name: "FastAPI", purpose: "Answers all requests", ...describeApi(health) },
    {
      name: "PostgreSQL",
      purpose: "Stores orders and assignments",
      ...describeDependency(health, "postgres"),
    },
    {
      name: "Redis",
      purpose: "Messages and rider positions",
      ...describeDependency(health, "redis"),
    },
    ...createWorkerRows(workers),
  ];
}

/**
 * State of every part of the backend.
 *
 * The API, PostgreSQL and Redis come from `GET /health`. The workers come from their heartbeats,
 * which only visitors with a demo session may read. All values are real, and what the backend does
 * not report is shown as such.
 */
export function SystemStatusPanel({ className }: { className?: string }) {
  const { health, lastCheckedAt, isChecking, checkNow } = useHealth();
  const { demo } = useDemoSession();
  const workers = useWorkers();
  const hasDemo = demo.status === "active";
  /** Asks for everything at once. */
  const checkAll = () => {
    checkNow();
    if (hasDemo) void workers.refetch({ cancelRefetch: false });
  };
  return (
    <Card aria-labelledby="system-status-title" className={className}>
      <CardHeader>
        <CardTitle id="system-status-title">System status</CardTitle>
        {/* Not disabled during a check: a disabled button would lose the keyboard focus. */}
        <Button variant="outline" size="sm" onClick={checkAll}>
          <RefreshCw aria-hidden="true" className={cn(isChecking && "animate-spin")} />
          Check now
        </Button>
      </CardHeader>
      <dl className="divide-y px-5">
        {createRows(health, hasDemo ? workers : undefined).map(
          ({ name, purpose, tone, label }) => (
            <div key={name} className="flex items-center justify-between gap-4 py-3">
              <dt>
                <span className="block font-medium">{name}</span>
                <span className="block text-sm text-muted-foreground">{purpose}</span>
              </dt>
              <dd className="shrink-0">
                <StatusIndicator tone={tone}>{label}</StatusIndicator>
              </dd>
            </div>
          ),
        )}
      </dl>
      <div className="border-t px-5 py-3 text-sm text-muted-foreground">
        {health.state === "unreachable" && (
          <p className="mb-1 text-foreground">{health.reason}</p>
        )}
        {lastCheckedAt ? (
          <p>
            Last checked at{" "}
            <time dateTime={lastCheckedAt.toISOString()} className="tabular-nums">
              {formatTime(lastCheckedAt.getTime())}
            </time>
          </p>
        ) : (
          <Skeleton className="my-0.5 h-4 w-40" />
        )}
      </div>
    </Card>
  );
}
