import { cn } from "cn";
import { serverClock } from "@/api/serverClock";
import { StatusShape } from "@/components/common/StatusIndicator";
import { countOf } from "@/features/operations/operationsTexts";
import type { ApiCall } from "@/features/scenarios/recordCalls";
import { describeStep } from "@/features/scenarios/runTexts";
import type { Check, RunState, StepState, Waiting } from "@/features/scenarios/scenario";
import { useNow } from "@/hooks/useNow";
import { formatMilliseconds } from "@/lib/format";

/** What the run is waiting for, with a countdown if the end is known. */
function WaitingText({ waiting: { label, endsAt, latest } }: { waiting: Waiting }) {
  const now = useNow(500);
  const seconds =
    endsAt === null ? null : Math.ceil((endsAt - serverClock.toServerTime(now)) / 1000);
  return (
    <p className="mt-1 text-sm text-muted-foreground">
      {label}
      {seconds !== null && (
        <span className="font-medium text-foreground tabular-nums">
          {" "}
          {seconds > 0 ? `${seconds} s` : "0 s, now the backend has to notice it"}
        </span>
      )}
      {latest && <span className="block">Latest answer: {latest}</span>}
    </p>
  );
}

/** A statement, whether it was true, and what the backend has answered. */
function CheckItem({ check: { label, hasPassed, evidence } }: { check: Check }) {
  return (
    <li className="flex items-start gap-2">
      <StatusShape tone={hasPassed ? "ok" : "down"} className="mt-[0.3rem] size-2.5" />
      <span className="min-w-0">
        <span className="sr-only">{hasPassed ? "True: " : "Not true: "}</span>
        {label}
        <span className="block break-words text-muted-foreground">{evidence}</span>
      </span>
    </li>
  );
}

/** Lists the real requests of a step with the real answers. */
function CallTable({ calls }: { calls: ApiCall[] }) {
  return (
    <ul className="mt-2 space-y-1.5 border-l-2 pl-3">
      {calls.map(({ who, method, path, status, refusal, durationMs, count }, index) => (
        <li key={index} className="break-words">
          <span className="text-muted-foreground">{who}</span>{" "}
          <span className="font-mono text-[0.8125rem]">
            {method} {path}
          </span>{" "}
          <span className="font-medium tabular-nums">{status ?? "no answer"}</span>{" "}
          <span className="text-muted-foreground tabular-nums">
            {formatMilliseconds(durationMs)}
            {count > 1 && `, asked ${count} times`}
          </span>
          {refusal && <span className="block text-muted-foreground">{refusal}</span>}
        </li>
      ))}
    </ul>
  );
}

/** One step with everything that is known about it. */
function StepItem({
  step,
  number,
  waiting,
}: {
  step: StepState;
  number: number;
  waiting: Waiting | null;
}) {
  const { title, status, startedAt, finishedAt, checks, calls, problem } = step;
  const { tone, label } = describeStep(step);
  const wasRun = startedAt !== null;
  // A wrong check says the same already, right above.
  const hasWrongCheck = checks.some(({ hasPassed }) => !hasPassed);
  return (
    <li
      aria-current={status === "RUNNING" ? "step" : undefined}
      className={cn(
        "grid grid-cols-[1.75rem_minmax(0,1fr)_auto] gap-x-2 px-5 py-3 aria-[current=step]:bg-muted",
        !wasRun && "text-muted-foreground",
      )}
    >
      <span className="text-sm leading-6 text-muted-foreground tabular-nums">
        {number}.
      </span>
      <div className="min-w-0">
        <p className={cn("flex items-start gap-2", wasRun && "font-medium")}>
          <StatusShape tone={tone} className="mt-1.5" />
          <span>
            {title}
            <span className="sr-only">, {label.toLowerCase()}</span>
          </span>
        </p>
        <div className="pl-5">
          {waiting && <WaitingText waiting={waiting} />}
          {checks.length > 0 && (
            <ul aria-label="Checks" className="mt-1.5 space-y-1.5 text-sm">
              {checks.map((check, index) => (
                <CheckItem key={index} check={check} />
              ))}
            </ul>
          )}
          {problem && !hasWrongCheck && (
            <p className="mt-1.5 text-sm font-medium break-words">{problem}</p>
          )}
          {calls.length > 0 && (
            <details className="mt-1.5 text-sm">
              <summary className="w-fit cursor-pointer rounded-sm text-muted-foreground underline decoration-border-strong underline-offset-4 hover:text-foreground">
                {countOf(calls.length, "real request")}
              </summary>
              <CallTable calls={calls} />
            </details>
          )}
        </div>
      </div>
      <span className="text-sm leading-6 text-muted-foreground tabular-nums">
        {startedAt !== null && finishedAt !== null
          ? formatMilliseconds(finishedAt - startedAt)
          : status === "RUNNING"
            ? "now"
            : ""}
      </span>
    </li>
  );
}

/** All steps of a run, in the sequence in which they are done. */
export function StepList({ run }: { run: RunState }) {
  return (
    <ol aria-label="Steps" className="divide-y">
      {run.steps.map((step, index) => (
        <StepItem
          key={index}
          step={step}
          number={index + 1}
          waiting={step.status === "RUNNING" ? run.waiting : null}
        />
      ))}
    </ol>
  );
}
