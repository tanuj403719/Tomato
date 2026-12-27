import { StatusIndicator, type StatusTone } from "@/components/common/StatusIndicator";
import type { HealthState } from "@/features/health/healthState";
import { useHealth } from "@/features/health/useHealth";
import type { HealthResponse } from "@/types/api";

/** Names the dependencies that are down. Short, because it must fit into the header of a phone. */
function describeOutage({ postgres, redis }: HealthResponse["dependencies"]): string {
  if (postgres === "down" && redis === "down") return "Databases down";
  return postgres === "down" ? "PostgreSQL down" : "Redis down";
}

/**
 * Describes the state in a few words. It says "API" and never "system", because nobody checks the
 * workers.
 */
function describe(health: HealthState): { tone: StatusTone; label: string } {
  switch (health.state) {
    case "checking":
      return { tone: "loading", label: "Checking API" };
    case "healthy":
      return { tone: "ok", label: "API online" };
    case "unhealthy":
      return { tone: "warning", label: describeOutage(health.dependencies) };
    case "unreachable":
      return { tone: "down", label: "API unreachable" };
  }
}

/**
 * Short state of the API for headers and sidebars.
 *
 * `role="status"` makes screen readers read a change aloud, but not every repeated check: the
 * text stays the same then.
 */
export function ApiStatusIndicator({ className }: { className?: string }) {
  const { health } = useHealth();
  const { tone, label } = describe(health);
  return (
    <div role="status" className={className}>
      <StatusIndicator tone={tone}>{label}</StatusIndicator>
    </div>
  );
}
