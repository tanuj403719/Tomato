import { cn } from "cn";
import { Link, useLocation } from "react-router";
import { StatusShape } from "@/components/common/StatusIndicator";
import { Button } from "@/components/ui/button";
import { operationsPath } from "@/features/operations/sections";
import { describeRun } from "@/features/scenarios/runTexts";
import { currentStep, type RunState } from "@/features/scenarios/scenario";
import { useCurrentRun, useScenarioRunner } from "@/features/scenarios/ScenarioContext";

/** The banner itself, for a run that exists. */
function Banner({ run, className }: { run: RunState; className?: string }) {
  const { cancel, markSeen } = useScenarioRunner();
  const isRunning = run.status === "RUNNING";
  const step = currentStep(run);
  const { tone, label } = describeRun(run);
  return (
    <aside
      aria-label="Demo scenario"
      className={cn("border-b bg-card px-gutter py-2.5 text-sm", className)}
    >
      <div className="mx-auto flex max-w-page flex-wrap items-center justify-between gap-x-6 gap-y-2">
        <p role="status" className="flex min-w-0 items-start gap-2.5">
          <StatusShape tone={tone} className="mt-1" />
          <span>
            <span className="font-medium">
              {run.scenario.name}: {label.toLowerCase()}
            </span>
            {isRunning && (
              <span className="block text-muted-foreground">
                Step {step + 1} of {run.steps.length}: {run.steps[step]!.title}. Keep this
                tab open, and leave the riders and orders alone until it is over.
              </span>
            )}
          </span>
        </p>
        <div className="flex gap-2">
          <Button asChild variant="outline" size="sm">
            <Link to={operationsPath("scenarios")}>
              {isRunning ? "Show the steps" : "Show the result"}
            </Link>
          </Button>
          <Button variant="ghost" size="sm" onClick={isRunning ? cancel : markSeen}>
            {isRunning ? "Cancel" : "Close"}
          </Button>
        </div>
      </div>
    </aside>
  );
}

/**
 * Reminds the visitor of a scenario while they look at other pages, and tells them how it ended.
 * The page of the scenarios shows all of that itself.
 */
export function RunBanner({ className }: { className?: string }) {
  const run = useCurrentRun();
  const { pathname } = useLocation();
  if (!run || pathname === operationsPath("scenarios")) return null;
  if (run.status !== "RUNNING" && run.wasSeen) return null;
  return <Banner run={run} className={className} />;
}
