import { Lock } from "lucide-react";
import { useState } from "react";
import { EmptyState } from "@/components/common/EmptyState";
import { Notice } from "@/components/common/Notice";
import { StatusIndicator } from "@/components/common/StatusIndicator";
import { TimeAgo } from "@/components/common/TimeAgo";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { TextField } from "@/components/ui/field";
import { Cell, ColumnHeader, RowHeader, Table } from "@/components/ui/table";
import { WORKER_STATE, WORKERS } from "@/features/operations/operationsTexts";
import { Answer, StatGrid, StatTile } from "@/features/operations/parts";
import {
  useOperatorSignIn,
  useOperatorSignOut,
  useSystemState,
} from "@/features/operations/useOperator";
import { formatDateTime, formatDuration, formatTime } from "@/lib/format";
import type { SystemState } from "@/types/operations";

/** Explanation for a number whose server did not answer. */
const NO_ANSWER =
  "Its server did not answer. That does not mean that nothing is waiting.";

/** Asks for the operator code. */
function OperatorSignIn() {
  const [code, setCode] = useState("");
  const { mutate, isPending, error } = useOperatorSignIn();
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        mutate(code.trim());
      }}
      className="flex max-w-md flex-wrap items-start gap-3"
    >
      <TextField
        label="Operator code"
        // Dots instead of letters, because the screen may be on a projector.
        type="password"
        name="operator-code"
        autoComplete="off"
        required
        maxLength={200}
        value={code}
        onChange={(event) => setCode(event.target.value)}
        className="min-w-52 grow"
        hint="Only for operators. The demo does not need it."
      />
      <Button type="submit" disabled={isPending} className="mt-7">
        {isPending ? "Checking…" : "Sign in"}
      </Button>
      {error && (
        <p role="alert" className="basis-full text-sm font-medium text-status-down">
          {error.message}
        </p>
      )}
    </form>
  );
}

/** Everything that is waiting anywhere. Each number is a different kind of waiting. */
function Queues({ system }: { system: SystemState }) {
  const { outbox, stream, jobs, offers, refunds, rejected_messages: rejected } = system;
  return (
    <StatGrid>
      <StatTile label="Outbox: waiting" value={outbox?.waiting ?? null}>
        {outbox
          ? `Events that Redis has not confirmed. ${outbox.due} should be sent now, ${outbox.retrying} failed before.${
              outbox.oldest_age_seconds === null
                ? ""
                : ` The oldest has waited ${formatDuration(outbox.oldest_age_seconds * 1000)}.`
            }`
          : NO_ANSWER}
      </StatTile>
      <StatTile label="Stream: not received" value={stream?.undelivered ?? null}>
        {stream
          ? "Messages that no dispatch worker has taken yet. Its name in Redis is “lag”."
          : NO_ANSWER}
      </StatTile>
      <StatTile label="Stream: not confirmed" value={stream?.unconfirmed ?? null}>
        {stream
          ? "Taken by a worker, but not finished: in progress, or the worker has crashed."
          : NO_ANSWER}
      </StatTile>
      <StatTile label="Stream: length" value={stream?.entries ?? null}>
        {stream
          ? "Also contains finished messages, so a large number is normal."
          : NO_ANSWER}
      </StatTile>
      <StatTile label="Dispatch jobs: due" value={jobs?.due ?? null}>
        {jobs
          ? `Work for right now. ${jobs.unfinished} are unfinished, but most of them wait for the answer of a rider.`
          : NO_ANSWER}
      </StatTile>
      <StatTile label="Dispatch jobs: failing" value={jobs?.failing ?? null}>
        {jobs
          ? jobs.failures.length
            ? `Reasons: ${jobs.failures.map(({ reason, count }) => `${reason} (${count})`).join(", ")}.`
            : "Searches whose latest attempt had a technical problem."
          : NO_ANSWER}
      </StatTile>
      <StatTile label="Open offers" value={offers?.open ?? null}>
        {offers
          ? `${offers.overdue} more are overdue and wait for a worker to close them.`
          : NO_ANSWER}
      </StatTile>
      <StatTile label="Refunds: open" value={refunds?.open ?? null}>
        {refunds
          ? `Money of cancelled orders that is not back yet. ${refunds.due} should be sent now, ${refunds.retrying} failed before.`
          : NO_ANSWER}
      </StatTile>
      <StatTile label="Refunds: gave up" value={refunds?.failed ?? null}>
        {refunds
          ? "All automatic attempts have failed, so a person has to look."
          : NO_ANSWER}
      </StatTile>
      <StatTile
        label="Rejected messages"
        value={
          rejected && `${rejected.count}${rejected.is_limit_reached ? " or more" : ""}`
        }
      >
        {rejected
          ? `Nobody could use them, so a person has to look.${
              rejected.latest_at
                ? ` The latest is from ${formatDateTime(rejected.latest_at)}.`
                : ""
            }`
          : NO_ANSWER}
      </StatTile>
    </StatGrid>
  );
}

/** Every process that has reported within the last day. */
function Processes({ system: { workers } }: { system: SystemState }) {
  const rows = workers.flatMap(({ type, instances }) =>
    instances.map((instance) => ({ type, ...instance })),
  );
  if (!rows.length) {
    return (
      <div className="space-y-2 px-5 pb-5">
        {workers.map(({ type, state }) => (
          <p key={type} className="flex flex-wrap items-center gap-x-3 text-sm">
            <span className="font-medium">{WORKERS[type].name}</span>
            <StatusIndicator tone={WORKER_STATE[state].tone}>
              {WORKER_STATE[state].label}
            </StatusIndicator>
          </p>
        ))}
      </div>
    );
  }
  return (
    <Table label="Worker processes">
      <thead>
        <tr>
          {[
            "Worker",
            "Process",
            "State",
            "Last heartbeat",
            "Last success",
            "Problems",
          ].map((name) => (
            <ColumnHeader key={name}>{name}</ColumnHeader>
          ))}
        </tr>
      </thead>
      <tbody className="divide-y">
        {rows.map((row) => {
          const { tone, label } = WORKER_STATE[row.state];
          const problems = Object.entries(row.problems);
          return (
            <tr key={row.id}>
              <RowHeader className="whitespace-nowrap">
                {WORKERS[row.type].name}
              </RowHeader>
              <Cell className="font-mono text-[0.8125rem] whitespace-nowrap">
                {row.id}
              </Cell>
              <Cell className="whitespace-nowrap">
                <StatusIndicator tone={tone} className="font-normal">
                  {label}
                </StatusIndicator>
              </Cell>
              <Cell className="whitespace-nowrap">
                <TimeAgo at={row.last_heartbeat_at} />
              </Cell>
              <Cell className="whitespace-nowrap">
                {row.last_success_at ? <TimeAgo at={row.last_success_at} /> : "–"}
              </Cell>
              <Cell>
                {problems.length
                  ? problems.map(([loop, problem]) => `${loop}: ${problem}`).join(", ")
                  : "None"}
              </Cell>
            </tr>
          );
        })}
      </tbody>
    </Table>
  );
}

/** The numbers of the whole system, and the button to leave. */
function SystemDetails({ system }: { system: SystemState }) {
  const signOut = useOperatorSignOut();
  return (
    <>
      <CardContent className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-sm text-muted-foreground">
            Counted at{" "}
            <span className="tabular-nums">{formatTime(system.checked_at)}</span>, for all
            users together.
          </p>
          <Button
            variant="outline"
            size="sm"
            disabled={signOut.isPending}
            onClick={() => signOut.mutate()}
          >
            Sign out
          </Button>
        </div>
        <Queues system={system} />
      </CardContent>
      <h3 className="border-t px-5 pt-5 pb-2 text-lg font-semibold">Worker processes</h3>
      <Processes system={system} />
      <p className="border-t px-5 py-3 text-sm text-muted-foreground">
        A process without a heartbeat for {system.silent_after_seconds} seconds counts as
        silent. It may have crashed, or it cannot reach Redis.
      </p>
    </>
  );
}

/** The sign-in or the numbers, depending on what the server answers. */
function OperatorView() {
  const query = useSystemState();
  return (
    <>
      {query.error && query.data && (
        <Notice tone="warning" className="mx-5 mt-5">
          This is out of date. {query.error.message}
        </Notice>
      )}
      <Answer query={query} what="the state of the system">
        {(view) => {
          switch (view.access) {
            case "disabled":
              return (
                <EmptyState icon={Lock} title="Switched off on this server">
                  This server has no operator code. Your demo does not need one.
                </EmptyState>
              );
            case "signed-out":
              return (
                <CardContent>
                  <OperatorSignIn />
                </CardContent>
              );
            case "signed-in":
              return <SystemDetails system={view.system} />;
          }
        }}
      </Answer>
    </>
  );
}

/**
 * Queues and workers of the whole system, for operators only.
 *
 * This component protects nothing, and it need not: the backend refuses the numbers to everybody
 * without the cookie of an operator. A demo session is not enough, because the numbers contain the
 * traffic of all users.
 *
 * It is closed at first, and then it asks the server nothing. Almost everybody here is a visitor.
 * Their questions would only be refused, which fills the logs of the server and the console of the
 * browser with refusals that mean nothing.
 */
export function OperatorPanel() {
  const [isOpen, setIsOpen] = useState(false);
  return (
    <Card aria-labelledby="operator-title">
      <CardHeader>
        <CardTitle id="operator-title">Whole system</CardTitle>
        <div className="flex flex-wrap items-center gap-3">
          <Badge>Only for operators</Badge>
          <Button
            variant="outline"
            size="sm"
            aria-expanded={isOpen}
            onClick={() => setIsOpen(!isOpen)}
          >
            {isOpen ? "Close operator view" : "Open operator view"}
          </Button>
        </div>
      </CardHeader>
      <CardContent>
        <p className="max-w-prose text-sm text-muted-foreground">
          The queues and workers of all users together. A demo session is therefore not
          enough to see them: operators have a code of their own.
        </p>
      </CardContent>
      {/* Removed when it is closed, and the numbers with it. */}
      {isOpen && <OperatorView />}
    </Card>
  );
}
