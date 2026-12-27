import { Square } from "lucide-react";
import { useEffect, useRef } from "react";
import { Link } from "react-router";
import { Fact, FactList } from "@/components/common/FactList";
import { Notice } from "@/components/common/Notice";
import { StatusIndicator } from "@/components/common/StatusIndicator";
import { MapPanel } from "@/components/map/MapPanel";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { config } from "@/config";
import { customerOrderPath } from "@/config/portals";
import { ActivityList } from "@/features/operations/ActivityList";
import { createFleetPoints, useFleetMap } from "@/features/operations/fleetPoints";
import { countOf } from "@/features/operations/operationsTexts";
import { operationsOrderPath, operationsPath } from "@/features/operations/sections";
import { useActorName } from "@/features/operations/useActorName";
import { useActivity, useFreshness } from "@/features/operations/useOperations";
import { countChecks, describeRun } from "@/features/scenarios/runTexts";
import { currentStep, wasBlocked, type RunState } from "@/features/scenarios/scenario";
import { useScenarioRunner } from "@/features/scenarios/ScenarioContext";
import { StepList } from "@/features/scenarios/StepList";
import { useNow } from "@/hooks/useNow";
import { formatMilliseconds, formatTime, shortId } from "@/lib/format";

/** Most records of the timeline beside a run. The page "Dispatch activity" has all of them. */
const MAX_ENTRIES = 8;

const LINK_CLASSES =
  "rounded-sm underline decoration-border-strong underline-offset-4 hover:decoration-foreground";

/** How long a run has been going on, or how long it took. */
function Elapsed({ run }: { run: RunState }) {
  const now = useNow(500);
  return (
    <span className="text-sm text-muted-foreground tabular-nums">
      {formatMilliseconds(Math.max(0, (run.finishedAt ?? now) - run.startedAt))}
    </span>
  );
}

/** What the visitor has to know while a run goes on. */
function RunningNotice({ run }: { run: RunState }) {
  return (
    <Notice tone="loading">
      <p className="font-medium">
        Keep this browser tab open and visible until the scenario is over.
      </p>
      <p className="text-muted-foreground">
        It plays the phones of the customers, the restaurants and the riders. In this tab,
        you can open other pages, for example the{" "}
        <Link to={operationsPath("map")} className={LINK_CLASSES}>
          fleet map
        </Link>
        . The scenario goes on.
      </p>
      <p className="text-muted-foreground">
        Cancelling stops all further steps. It does not undo what the backend has already
        stored. {run.scenario.afterCancelling}
      </p>
    </Notice>
  );
}

/** How a run has ended, and what to do about it. */
function Outcome({ run }: { run: RunState }) {
  const { passed, total } = countChecks(run);
  const { scenario, status, problem } = run;
  if (status === "SUCCEEDED") {
    return (
      <Notice tone="ok">
        <p className="font-medium">
          Passed: {countOf(total, "check")}, all of them true.
        </p>
        <p className="text-muted-foreground">
          Every check compared a real answer of the backend with what must be true.
        </p>
      </Notice>
    );
  }
  if (wasBlocked(run)) {
    return (
      <Notice tone="warning">
        <p className="font-medium">The scenario could not start.</p>
        <p>{problem}</p>
        <p className="text-muted-foreground">Nothing was changed.</p>
      </Notice>
    );
  }
  return (
    <Notice tone={status === "FAILED" ? "down" : "unknown"}>
      <p className="font-medium">
        {status === "FAILED" ? "The scenario failed." : "The scenario was cancelled."}
      </p>
      <p>{problem}</p>
      <p className="text-muted-foreground">
        {passed} of {countOf(total, "check")} were true until then. What the backend has
        already stored was not undone. {scenario.afterCancelling}
      </p>
    </Notice>
  );
}

/** Pages on which the visitor can check the result themselves. */
function OrderPages({ run: { orders, status } }: { run: RunState }) {
  if (!orders.length) return null;
  return (
    <section aria-label="Orders of this scenario" className="text-sm">
      <h3 className="text-base font-semibold">Orders of this scenario</h3>
      <ul className="mt-1.5 space-y-1.5">
        {orders.map(({ id, customerNumber }) => (
          <li key={id} className="flex flex-wrap gap-x-4 gap-y-0.5">
            <span className="font-medium" title={id}>
              {shortId(id)}
            </span>
            <Link to={operationsOrderPath(id)} className={LINK_CLASSES}>
              Whole history <span className="sr-only">of order {shortId(id)}</span>
            </Link>
            <Link to={customerOrderPath(id, customerNumber)} className={LINK_CLASSES}>
              {status === "RUNNING" ? "Follow it live" : "Page of the customer"}
              <span className="sr-only">, order {shortId(id)}</span>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** The records that the backend has written about the orders of a run. */
function Records({ run: { orders, status } }: { run: RunState }) {
  const { data, error, refetch } = useActivity(
    { kinds: [], orderId: null },
    { cursor: null, limit: 50 },
  );
  // Usually the page asks every five seconds, but a whole scenario can be over in two. So it also
  // asks when there is a new order, and once more when everything has happened.
  useEffect(() => {
    void refetch();
  }, [orders.length, status, refetch]);
  if (!orders.length) return null;
  const entries = (data?.entries ?? []).filter(({ order_id }) =>
    orders.some(({ id }) => id === order_id),
  );
  return (
    <section aria-label="Records of the backend">
      <h3 className="text-base font-semibold">What the backend has recorded</h3>
      <p className="mt-0.5 text-sm text-muted-foreground">
        The newest entries from the database.{" "}
        <Link to={operationsPath("activity")} className={LINK_CLASSES}>
          Show all
        </Link>
      </p>
      {error && !data ? (
        <p className="mt-2 text-sm">The records could not be loaded. {error.message}</p>
      ) : entries.length ? (
        <div className="-mx-5 mt-2 border-y">
          <ActivityList entries={entries.slice(0, MAX_ENTRIES)} />
        </div>
      ) : (
        <p className="mt-2 text-sm text-muted-foreground">Nothing yet.</p>
      )}
    </section>
  );
}

/** The riders on a map, as the backend knows them. */
function RunMap() {
  const { fleet, activeOrders, restaurants } = useFleetMap();
  const { isStale } = useFreshness([fleet, activeOrders]);
  const nameOf = useActorName();
  const [restaurant] = restaurants.data ?? [];
  if (!fleet.data || !restaurant) return null;
  const { riders, search_radius_km } = fleet.data;
  const areas = [
    {
      centre: { lat: restaurant.latitude, lng: restaurant.longitude },
      radiusKm: search_radius_km,
    },
  ];
  return (
    <section aria-label="Map">
      <h3 className="text-base font-semibold">Where everybody is</h3>
      <p className="mt-0.5 mb-2 text-sm text-muted-foreground">
        Positions that the backend has stored, updated every 5 seconds. The circle is the
        search radius of {search_radius_km} km around {restaurant.name}. The simulated
        riders move at {config.riderSpeedKmh} km/h and in a straight line, much faster
        than real ones.
      </p>
      <MapPanel
        label="Map of the scenario"
        mapClassName="h-72"
        hasVisibleList={false}
        areas={areas}
        points={createFleetPoints({
          riders,
          orders: activeOrders.data?.orders ?? [],
          restaurants: restaurants.data ?? [],
          nameOf,
          isStale,
        })}
      />
    </section>
  );
}

/**
 * Everything about the current or latest run.
 *
 * @param isNew - True if the visitor has just started it on this page. Then the keyboard focus moves
 *   here, because the button they have pressed can be far below.
 */
export function RunPanel({ run, isNew }: { run: RunState; isNew: boolean }) {
  const { cancel, markSeen } = useScenarioRunner();
  const titleRef = useRef<HTMLHeadingElement>(null);
  const isRunning = run.status === "RUNNING";
  const { tone, label } = describeRun(run);
  const step = currentStep(run);

  useEffect(() => {
    if (isNew) titleRef.current?.focus();
  }, [isNew]);
  useEffect(() => {
    if (!isRunning) markSeen();
  }, [isRunning, markSeen]);

  return (
    <Card aria-labelledby="run-title">
      <CardHeader>
        <CardTitle id="run-title" ref={titleRef} tabIndex={-1}>
          {run.scenario.name}
        </CardTitle>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <StatusIndicator tone={tone}>{label}</StatusIndicator>
          <Elapsed run={run} />
          {isRunning && (
            <Button variant="outline" size="sm" onClick={cancel}>
              <Square aria-hidden="true" />
              Cancel
            </Button>
          )}
        </div>
      </CardHeader>
      {/* Read aloud by screen readers whenever it changes. Everything else would be too much. */}
      <p role="status" className="sr-only">
        {isRunning
          ? `Step ${step + 1} of ${run.steps.length}: ${run.steps[step]?.title}`
          : `${run.scenario.name}: ${label}`}
      </p>
      <div className="grid xl:grid-cols-[minmax(0,1fr)_26rem]">
        <div className="min-w-0">
          <div className="p-5 pb-3">
            {isRunning ? <RunningNotice run={run} /> : <Outcome run={run} />}
          </div>
          {run.status === "SUCCEEDED" && (
            <section aria-label="Explanation" className="px-5 pb-3">
              <h3 className="text-base font-semibold">What you have just seen</h3>
              {run.scenario.lesson.map((paragraph) => (
                <p key={paragraph} className="mt-1.5 max-w-prose text-sm">
                  {paragraph}
                </p>
              ))}
            </section>
          )}
          <StepList run={run} />
        </div>
        <CardContent className="space-y-6 border-t xl:border-t-0 xl:border-l">
          <p className="text-sm text-muted-foreground">
            Started at {formatTime(run.startedAt)}
            {run.finishedAt !== null && `, ended at ${formatTime(run.finishedAt)}`}.
          </p>
          {run.facts.length > 0 && (
            <section aria-label="Values of this run">
              <h3 className="text-base font-semibold">Values of this run</h3>
              <FactList className="mt-1">
                {run.facts.map(({ name, value }) => (
                  <Fact key={name} name={name}>
                    <span className="break-all tabular-nums">{value}</span>
                  </Fact>
                ))}
              </FactList>
            </section>
          )}
          {run.scenario.hasMap && <RunMap />}
          <OrderPages run={run} />
          <Records run={run} />
        </CardContent>
      </div>
    </Card>
  );
}
