import { useState } from "react";
import { Notice } from "@/components/common/Notice";
import { Button } from "@/components/ui/button";
import { OperationsPage } from "@/features/operations/parts";
import { operationsSections } from "@/features/operations/sections";
import { finishOpenOrders } from "@/features/scenarios/definitions/finishOpenOrders";
import { ReliabilityEvidence } from "@/features/scenarios/ReliabilityEvidence";
import { canCoordinateTabs } from "@/features/scenarios/runLock";
import { forgetRunNote, readRunNote, type RunNote } from "@/features/scenarios/runNote";
import { RunPanel } from "@/features/scenarios/RunPanel";
import { wasBlocked, type ScenarioDefinition } from "@/features/scenarios/scenario";
import { ScenarioCard } from "@/features/scenarios/ScenarioCard";
import {
  useCurrentRun,
  useRunInAnotherTab,
  useScenarioRunner,
} from "@/features/scenarios/ScenarioContext";
import { findScenario, scenarios } from "@/features/scenarios/scenarios";
import { useActiveDemo } from "@/features/session/DemoSessionContext";
import { EndDemoButton } from "@/features/session/EndDemoButton";
import { RequireDemo } from "@/features/session/RequireDemo";
import { formatDuration, shortId } from "@/lib/format";

/** Offers two ways out if older orders occupy the riders. Nothing is ever deleted by itself. */
function TidyUp({
  isLocked,
  onStart,
}: {
  isLocked: boolean;
  onStart: (scenario: ScenarioDefinition) => void;
}) {
  return (
    <section
      aria-label="Tidy up"
      className="flex flex-wrap items-center justify-between gap-x-8 gap-y-3 rounded-lg border bg-card px-5 py-4 text-sm"
    >
      <div className="max-w-prose">
        <p className="font-medium">Is an older order in the way?</p>
        <p className="mt-0.5 text-muted-foreground">
          Let the riders deliver everything that is still open, or end this demo and start
          a new one. A fresh demo has new riders and no orders.
        </p>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button
          variant="outline"
          size="sm"
          disabled={isLocked}
          onClick={() => onStart(finishOpenOrders)}
        >
          Finish the open orders
        </Button>
        <EndDemoButton />
      </div>
    </section>
  );
}

/** Explains a run that has disappeared because the page was loaded again. */
function InterruptedNotice({ note, onClose }: { note: RunNote; onClose: () => void }) {
  return (
    <Notice tone="warning">
      <p className="font-medium">
        The scenario “{findScenario(note.scenarioId)?.name ?? note.scenarioId}” was
        interrupted, because this page was loaded again.
      </p>
      <p className="text-muted-foreground">
        It was at the step “{note.step}”. What the backend had already stored is still
        there
        {note.orderIds.length > 0 && `: order ${note.orderIds.map(shortId).join(", ")}`}.
      </p>
      <Button variant="outline" size="sm" className="mt-1" onClick={onClose}>
        Close
      </Button>
    </Notice>
  );
}

/** Everything that needs a demo session: the current run and the cards. */
function ScenarioCenter() {
  const { sessionId } = useActiveDemo();
  const runner = useScenarioRunner();
  const run = useCurrentRun();
  const { isElsewhere, checkAgain } = useRunInAnotherTab(sessionId);
  const [note, setNote] = useState(() => readRunNote(sessionId));
  // Start of the page's own run, so only that one takes the keyboard focus.
  const [hasStarted, setHasStarted] = useState(false);
  const isRunning = run?.status === "RUNNING";
  const isLocked = isRunning || isElsewhere;

  /** Starts a scenario, unless one is running already. */
  function start(scenario: ScenarioDefinition) {
    setNote(null);
    setHasStarted(true);
    void runner.start(scenario).then((wasStarted) => {
      if (!wasStarted) checkAgain();
    });
  }

  const [main, ...others] = scenarios;
  const totalSeconds = scenarios.reduce(
    (sum, { expectedSeconds }) => sum + expectedSeconds,
    0,
  );
  return (
    <div className="space-y-6">
      {isElsewhere && !isRunning && (
        <Notice tone="warning">
          <p className="font-medium">A scenario is running in another tab.</p>
          <p className="text-muted-foreground">
            Both tabs share the same demo and the same riders, so only one scenario can
            run at a time. This page notices by itself when it is over.
          </p>
        </Notice>
      )}
      {note && !run && !isElsewhere && (
        <InterruptedNotice
          note={note}
          onClose={() => {
            forgetRunNote();
            setNote(null);
          }}
        />
      )}
      {run && <RunPanel key={run.startedAt} run={run} isNew={hasStarted} />}
      {((run && !isRunning && (run.status !== "SUCCEEDED" || wasBlocked(run))) ||
        (note && !run)) && <TidyUp isLocked={isLocked} onStart={start} />}
      <ScenarioCard scenario={main!} isMain isLocked={isLocked} onStart={start} />
      <div className="grid gap-4 md:grid-cols-2 2xl:grid-cols-3">
        {others.map((scenario) => (
          <ScenarioCard
            key={scenario.id}
            scenario={scenario}
            isLocked={isLocked}
            onStart={start}
          />
        ))}
      </div>
      <p className="max-w-prose text-sm text-muted-foreground">
        All {scenarios.length} together take about {formatDuration(totalSeconds * 1000)}.
        They use the ordinary API with the tokens of your own customers, restaurants and
        riders, so they can do nothing that you could not do by hand in the portals.
        {!canCoordinateTabs() &&
          " Without HTTPS, this browser cannot coordinate several tabs. Please use only one."}
      </p>
    </div>
  );
}

/** Page on which real situations are played, and what happens when something breaks. */
export function ScenariosPage() {
  const { title, description } = operationsSections.scenarios;
  return (
    <OperationsPage
      title={title}
      description={description}
      guide="scenarios"
      needsDemo={false}
    >
      <RequireDemo>
        <ScenarioCenter />
      </RequireDemo>
      <ReliabilityEvidence />
    </OperationsPage>
  );
}
