import { cn } from "cn";
import { ArrowRight } from "lucide-react";
import type { ReactNode } from "react";
import { StatusIndicator } from "@/components/common/StatusIndicator";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { STAGES, WORKER_STATE } from "@/features/operations/operationsTexts";
import type { OperationsOverview, WorkerState } from "@/types/operations";

/** A number with its meaning. */
interface Count {
  value: number;
  text: string;
  /** The text for exactly one, if it is another one. */
  one?: string;
  /** Problems are only mentioned when there are any. */
  isProblem?: boolean;
}

/** One station of the way. */
function Station({
  name,
  explanation,
  state,
  counts,
  isLast = false,
}: {
  name: string;
  explanation: string;
  /** Sign of life of the program that works here. */
  state?: ReactNode;
  counts: Count[];
  isLast?: boolean;
}) {
  return (
    <li className="relative border-t-3 border-foreground pt-3">
      {!isLast && (
        <ArrowRight
          aria-hidden="true"
          className="absolute -top-3 -right-1 size-5 bg-card text-foreground max-lg:hidden"
        />
      )}
      <h3 className="text-lg font-semibold">{name}</h3>
      <p className="mt-0.5 text-sm text-muted-foreground">{explanation}</p>
      <ul className="mt-3 space-y-1 text-sm">
        {counts
          .filter(({ value, isProblem }) => !isProblem || value > 0)
          .map(({ value, text, one = text, isProblem }) => (
            <li key={text} className={cn(isProblem && "font-medium text-status-down")}>
              <span className="font-display text-xl font-semibold">{value}</span>{" "}
              {value === 1 ? one : text}
            </li>
          ))}
      </ul>
      {state && <div className="mt-2">{state}</div>}
    </li>
  );
}

/** Says whether the program at a station works. */
function WorkerSign({ state }: { state: WorkerState | undefined }) {
  const { tone, label } = state
    ? WORKER_STATE[state]
    : ({ tone: "loading", label: "Checking" } as const);
  return <StatusIndicator tone={tone}>{label}</StatusIndicator>;
}

interface PipelineProps {
  overview: OperationsOverview;
  /** States of the two programs, or undefined while they are loading. */
  publisher: WorkerState | undefined;
  dispatcher: WorkerState | undefined;
}

/**
 * The way of an event through the system, with the numbers of this demo.
 *
 * It shows why nothing gets lost: every station only lets go of an event when the next one has
 * confirmed it. If a worker stops, the number in front of it grows, and it continues later.
 */
export function Pipeline({
  overview: { orders, pipeline },
  publisher,
  dispatcher,
}: PipelineProps) {
  return (
    <Card aria-labelledby="pipeline-title">
      <CardHeader>
        <CardTitle id="pipeline-title">From the kitchen to a rider</CardTitle>
        <span className="text-sm text-muted-foreground">Numbers of your demo</span>
      </CardHeader>
      <ol className="grid gap-x-8 gap-y-6 p-5 sm:grid-cols-2 lg:grid-cols-4">
        <Station
          name={STAGES.api}
          explanation="Saves READY and the event in one transaction."
          counts={[{ value: orders.total, text: "orders", one: "order" }]}
        />
        <Station
          name={STAGES.outbox}
          explanation="Keeps every event until Redis has confirmed it."
          state={<WorkerSign state={publisher} />}
          counts={[
            {
              value: pipeline.events_waiting,
              text: "events waiting",
              one: "event waiting",
            },
            {
              value: pipeline.events_retrying,
              text: "of them failed before",
              isProblem: true,
            },
            { value: pipeline.events_rejected, text: "rejected", isProblem: true },
          ]}
        />
        <Station
          name={STAGES.stream}
          explanation="Hands each event to exactly one dispatch worker."
          counts={[
            {
              value: pipeline.events_published,
              text: "events published",
              one: "event published",
            },
          ]}
        />
        <Station
          name={STAGES.worker}
          explanation="Searches for riders and sends offers until one accepts."
          state={<WorkerSign state={dispatcher} />}
          counts={[
            { value: pipeline.jobs_searching, text: "searching now" },
            { value: pipeline.jobs_failing, text: "with problems", isProblem: true },
            { value: pipeline.jobs_finished, text: "finished" },
          ]}
          isLast
        />
      </ol>
    </Card>
  );
}
