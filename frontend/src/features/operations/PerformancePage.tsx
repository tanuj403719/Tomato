import { BenchmarkPanel } from "@/features/operations/BenchmarkPanel";
import { DemoPerformance } from "@/features/operations/DemoPerformance";
import { OperatorPanel } from "@/features/operations/OperatorPanel";
import { OperationsPage } from "@/features/operations/parts";
import { operationsSections } from "@/features/operations/sections";
import { RequireDemo } from "@/features/session/RequireDemo";

/**
 * Three kinds of numbers, which must never be confused:
 *
 * 1. what the running demo measures right now,
 * 2. what load tests have measured earlier,
 * 3. what is happening in the whole system, for operators only.
 *
 * Only the first one needs a demo, so the others are always there.
 */
export function PerformancePage() {
  const { title, description } = operationsSections.performance;
  return (
    <OperationsPage
      title={title}
      description={description}
      guide="performance"
      needsDemo={false}
    >
      <div className="space-y-6">
        <RequireDemo>
          <DemoPerformance />
        </RequireDemo>
        <BenchmarkPanel />
        <OperatorPanel />
      </div>
    </OperationsPage>
  );
}
