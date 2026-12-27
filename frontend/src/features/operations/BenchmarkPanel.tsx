import { useState } from "react";
import { Notice } from "@/components/common/Notice";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { SelectField } from "@/components/ui/field";
import {
  benchmarks,
  type BenchmarkRun,
  type BenchmarkStep,
} from "@/features/operations/benchmarks";
import { countOf } from "@/features/operations/operationsTexts";
import { StatGrid, StatTile } from "@/features/operations/parts";
import {
  PercentileLegend,
  PercentileTable,
  type PercentileRow,
} from "@/features/operations/PercentileTable";
import { formatDate, formatNumber } from "@/lib/format";

/** What the measured endpoints are for, in the sequence of an order. */
const ENDPOINTS: Record<string, string> = {
  "POST /api/orders": "Place an order",
  "POST /api/payments/webhook": "Confirm a payment",
  "POST /api/orders/{id}/status": "Change the status of an order",
  "POST /api/riders/{id}/location": "Send a location",
  "GET /api/riders/{id}/offers": "Look for offers",
  "POST /api/riders/{id}/offers/{id}/accept": "Accept an offer",
  "GET /api/orders/{id}": "Read an order",
  "GET /api/orders/{id}/track (until the snapshot)": "Open the live tracking",
};

/** What must be known before anybody draws a conclusion from the numbers. */
const LIMITATIONS = [
  "One laptop ran everything at once: the system, both databases and the simulated people.",
  "The tests were short. Problems that grow slowly, such as very large tables, cannot be seen.",
  "Cooking and riding took seconds instead of minutes, so that many orders fit into a test.",
  "Simulated people are more regular than real ones, and there was no network between them and the system.",
];

/** Translates the endpoints of a step into lines of the table. */
function toRows({ endpoints }: BenchmarkStep): PercentileRow[] {
  const known = Object.keys(ENDPOINTS);
  return Object.entries(endpoints)
    .sort(([a], [b]) => known.indexOf(a) - known.indexOf(b))
    .map(([path, values]) => ({ name: ENDPOINTS[path] ?? path, note: path, values }));
}

/** Translates the durations of dispatch into lines of the table. */
function toDispatchRows({ dispatch }: BenchmarkRun): PercentileRow[] {
  return [
    {
      name: "Ready to event in Redis",
      note: "Work of the outbox publisher",
      values: dispatch.ready_to_published,
    },
    {
      name: "Ready to first offer",
      note: "Also contains the search of the dispatch worker",
      values: dispatch.ready_to_first_offer,
    },
    {
      name: "Ready to rider assigned",
      note: "Also contains the simulated riders, who think before they accept",
      values: dispatch.ready_to_assigned,
    },
  ];
}

/** Names a step of a test with its load: "Step 2: 1,000 riders". */
function describeStep({ name, riders }: BenchmarkStep): string {
  return `${name.charAt(0).toUpperCase()}${name.slice(1)}: ${formatNumber(riders)} riders`;
}

/** Results of one step. */
function StepResults({ run, step }: { run: BenchmarkRun; step: BenchmarkStep }) {
  const { requests, orders_per_second, locations_per_second } = step;
  return (
    <StatGrid>
      <StatTile label="Requests" value={requests.attempted}>
        Sent in {step.seconds} seconds.
      </StatTile>
      <StatTile label="Unexpected failures" value={requests.failed}>
        {requests.refused_on_purpose} more were refused on purpose, for example when a
        rider was too late.
      </StatTile>
      <StatTile
        label="Orders per second"
        value={orders_per_second.created}
        unit={`of ${formatNumber(orders_per_second.planned)} planned`}
      >
        Each customer followed the delivery live, and {formatNumber(step.streams)} others
        did so from the start.
      </StatTile>
      <StatTile
        label="Locations per second"
        value={locations_per_second.stored}
        unit={`of ${formatNumber(locations_per_second.planned)} planned`}
      >
        Sent by {formatNumber(step.riders)} riders, one every 5 seconds.
      </StatTile>
      <StatTile label="Broken rules" value={run.rule_violations}>
        Counted after the whole test, for example an order with two riders.
      </StatTile>
    </StatGrid>
  );
}

/**
 * Results of earlier load tests.
 *
 * They are part of the website and never change while it is open. The heading, the badge and the
 * date say so, because a number that looks live but is not would be a lie.
 */
export function BenchmarkPanel() {
  const [runId, setRunId] = useState(benchmarks.runs[0]!.id);
  const [stepIndex, setStepIndex] = useState(0);
  const run = benchmarks.runs.find(({ id }) => id === runId) ?? benchmarks.runs[0]!;
  const step = run.steps[stepIndex] ?? run.steps[0]!;
  const { machine } = benchmarks;

  return (
    <Card aria-labelledby="benchmarks-title">
      <CardHeader>
        <CardTitle id="benchmarks-title">Earlier load tests</CardTitle>
        <Badge>Historical, not live</Badge>
      </CardHeader>
      <CardContent className="space-y-6">
        <p className="max-w-prose text-sm text-muted-foreground">
          Measured on {formatDate(run.started_at)} with simulated people on one laptop (
          {machine.processor}, {machine.cores} cores, {machine.memory_gib} GB memory
          {machine.low_power_mode === "on" && ", on battery in low power mode"}). Your
          demo has no influence on these numbers.
        </p>
        <div className="flex flex-wrap gap-4">
          <SelectField
            label="Test"
            className="w-full sm:w-80"
            value={run.id}
            onChange={(event) => {
              setRunId(event.target.value);
              setStepIndex(0);
            }}
          >
            {benchmarks.runs.map(({ id, title }) => (
              <option key={id} value={id}>
                {title}
              </option>
            ))}
          </SelectField>
          {run.steps.length > 1 && (
            <SelectField
              label="Part of the test"
              className="w-full sm:w-64"
              value={stepIndex}
              onChange={(event) => setStepIndex(Number(event.target.value))}
            >
              {run.steps.map((part, index) => (
                <option key={part.name} value={index}>
                  {describeStep(part)}
                </option>
              ))}
            </SelectField>
          )}
        </div>
        <p className="text-sm">
          {countOf(run.api_processes, "API process", "API processes")} and{" "}
          {countOf(run.dispatch_workers, "dispatch worker")},{" "}
          {countOf(run.offers_at_once, "offer")} at a time.
        </p>
        <StepResults run={run} step={step} />
        {run.stopped_because.length > 0 && (
          <Notice tone="warning">
            <p className="font-medium">
              This test increases the load until something is too slow, and then stops.
            </p>
            <p>The last part was too much for one API process on this laptop:</p>
            <ul className="list-disc pl-5">
              {run.stopped_because.map((reason) => (
                <li key={reason}>{reason}</li>
              ))}
            </ul>
            <p className="text-muted-foreground">
              This was judged before the last answers had arrived. The table below
              contains them, so its values are a little higher.
            </p>
          </Notice>
        )}
      </CardContent>
      <section aria-labelledby="latency-title" className="border-t">
        <div className="space-y-3 px-5 pt-5 pb-3">
          <h3 id="latency-title" className="text-lg font-semibold">
            How long requests took
          </h3>
          <PercentileLegend />
        </div>
        <PercentileTable label="Durations of the requests" rows={toRows(step)} />
      </section>
      <section aria-labelledby="dispatch-latency-title" className="border-t">
        <div className="px-5 pt-5 pb-3">
          <h3 id="dispatch-latency-title" className="text-lg font-semibold">
            How long dispatch took
          </h3>
          {run.steps.length > 1 && (
            <p className="text-sm text-muted-foreground">
              All parts of the test together.
            </p>
          )}
        </div>
        <PercentileTable label="Durations of dispatch" rows={toDispatchRows(run)} />
      </section>
      <section
        aria-labelledby="limits-title"
        className="border-t p-5 text-sm text-muted-foreground"
      >
        <h3 id="limits-title" className="text-lg font-semibold text-foreground">
          What these numbers do not say
        </h3>
        <ul className="mt-2 max-w-prose list-disc space-y-1 pl-5">
          {LIMITATIONS.map((limitation) => (
            <li key={limitation}>{limitation}</li>
          ))}
        </ul>
        <p className="mt-3">
          The complete report is in the project:{" "}
          <code className="break-words">{benchmarks.report}</code>
        </p>
      </section>
    </Card>
  );
}
