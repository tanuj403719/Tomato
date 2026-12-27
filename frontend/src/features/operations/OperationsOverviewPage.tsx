import { ArrowRight, Radio } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router";
import { EmptyState } from "@/components/common/EmptyState";
import { MapPanel } from "@/components/map/MapPanel";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  customerPortal,
  operationsPortal,
  restaurantPortal,
  riderPortal,
  type Portal,
} from "@/config/portals";
import { SystemStatusPanel } from "@/features/health/SystemStatusPanel";
import { ActivityList } from "@/features/operations/ActivityList";
import { createFleetPoints, useFleetMap } from "@/features/operations/fleetPoints";
import {
  Answer,
  FreshnessBar,
  OperationsPage,
  StatGrid,
  StatTile,
} from "@/features/operations/parts";
import { operationsPath } from "@/features/operations/sections";
import {
  useActivity,
  useFreshness,
  useOverview,
} from "@/features/operations/useOperations";
import { useActorName } from "@/features/operations/useActorName";
import { countOf } from "@/features/operations/operationsTexts";
import { useSecondsLeft } from "@/hooks/useSecondsLeft";
import { formatCountdown } from "@/lib/format";
import type { FleetState, OperationsOverview } from "@/types/operations";

/** Entries of the timeline on this page. */
const RECENT_ENTRIES = 8;

/** Link to a page with more, on the right side of a heading. */
function MoreLink({ to, children }: { to: string; children: ReactNode }) {
  return (
    <Link
      to={to}
      className="inline-flex items-center gap-1.5 rounded-sm text-sm font-medium underline decoration-border-strong underline-offset-4 hover:decoration-foreground"
    >
      {children}
      <ArrowRight aria-hidden="true" className="size-4" />
    </Link>
  );
}

/** Says how long the most urgent order can still be accepted. */
function NextDeadline({ at }: { at: string | null }) {
  const secondsLeft = useSecondsLeft(at);
  if (secondsLeft === null) return <>Paid orders that a restaurant has to accept.</>;
  return (
    <>
      Paid, but not accepted yet.{" "}
      {secondsLeft > 0 ? (
        <>
          The first one is cancelled in{" "}
          <span className="tabular-nums">{formatCountdown(secondsLeft)}</span>.
        </>
      ) : (
        "The time of the first one is over, so it is being cancelled."
      )}
    </>
  );
}

/** The most important numbers. Each one says what it counts. */
function OverviewTiles({
  overview: { riders, orders, capacity, open_offers, refunds },
  fleet,
}: {
  overview: OperationsOverview;
  /** Contains the limit after which a rider counts as offline. */
  fleet: FleetState | undefined;
}) {
  const orderList = operationsPath("orders");
  return (
    <StatGrid className="2xl:grid-cols-3">
      <StatTile
        label="Riders online"
        value={riders.online}
        unit={`of ${riders.total}`}
        to={operationsPath("riders")}
      >
        {riders.online === null
          ? "Redis does not answer, so nobody knows who is online."
          : `Sent a location within the last ${fleet?.online_timeout_seconds ?? "few"} seconds.`}
      </StatTile>
      <StatTile
        label="Active orders"
        value={orders.active}
        to={`${orderList}?status=active`}
      >
        Neither delivered nor cancelled.
      </StatTile>
      <StatTile
        label="Awaiting a restaurant"
        value={orders.awaiting_acceptance}
        to={`${orderList}?status=placed`}
      >
        <NextDeadline at={orders.next_acceptance_deadline} />
      </StatTile>
      <StatTile
        label="Awaiting a rider"
        value={orders.awaiting_assignment}
        to={`${orderList}?status=ready&dispatch=without-rider`}
      >
        The food is ready, but nobody has taken the order yet.
      </StatTile>
      <StatTile
        label="Open offers"
        value={open_offers}
        to={`${operationsPath("activity")}?show=offers`}
      >
        Riders can accept these right now.
      </StatTile>
      <StatTile
        label="Places taken"
        value={capacity.occupied}
        unit={`of ${capacity.total}`}
        to={operationsPath("riders")}
      >
        One place is one order. {capacity.free} are free
        {capacity.free_online !== null && `, ${capacity.free_online} of them online`}.
      </StatTile>
      <StatTile
        label="Delivered"
        value={orders.delivered}
        unit={`of ${orders.total}`}
        to={`${orderList}?status=delivered`}
      >
        Since the demo began.
      </StatTile>
      <StatTile
        label="Cancelled"
        value={orders.cancelled}
        unit={`of ${orders.total}`}
        to={`${orderList}?status=cancelled`}
      >
        Rejected by the restaurant, or not accepted in time.
      </StatTile>
      <StatTile
        label="Refunds completed"
        value={refunds.completed}
        unit={`of ${refunds.completed + refunds.pending + refunds.failed}`}
        to={`${operationsPath("activity")}?show=refunds`}
      >
        {refunds.pending} pending
        {refunds.retrying > 0 &&
          `, ${countOf(refunds.retrying, "of them", "of them")} after a failed attempt`}
        .{refunds.failed > 0 && ` ${refunds.failed} gave up and need a person.`}
      </StatTile>
    </StatGrid>
  );
}

/** What a visitor has to do before there is something to see. */
const FIRST_STEPS: { portal: Portal; text: string }[] = [
  { portal: riderPortal, text: "Choose a rider and start sending locations." },
  { portal: customerPortal, text: "Place an order and pay for it." },
  {
    portal: restaurantPortal,
    text: "Choose the same restaurant, accept the order in time and mark it as ready.",
  },
];

/** Shown instead of an empty timeline. An empty page alone would look broken. */
function FirstSteps() {
  return (
    <EmptyState icon={Radio} title="Nothing has happened in this demo yet">
      <p>Three steps bring this page to life:</p>
      <ol className="mt-2 list-decimal space-y-1 pl-5">
        {FIRST_STEPS.map(({ portal, text }) => (
          <li key={portal.path}>
            <Link
              to={portal.path}
              className="font-medium text-foreground underline underline-offset-4"
            >
              {portal.name}
            </Link>
            : {text}
          </li>
        ))}
      </ol>
      <p className="mt-2">
        Stay in this browser tab. The riders only move while it is open and visible.
      </p>
    </EmptyState>
  );
}

/** The page inside its frame. It needs a running demo. */
function OverviewContent() {
  const nameOf = useActorName();
  const overview = useOverview();
  const { fleet, activeOrders, restaurants } = useFleetMap();
  const activity = useActivity(
    { kinds: [], orderId: null },
    { cursor: null, limit: RECENT_ENTRIES },
  );
  const freshness = useFreshness([overview, fleet, activeOrders, activity]);

  return (
    <>
      <FreshnessBar freshness={freshness} />
      <div className="space-y-6">
        {overview.data ? (
          <OverviewTiles overview={overview.data} fleet={fleet.data} />
        ) : (
          <Card>
            <Answer query={overview} what="the numbers">
              {() => null}
            </Answer>
          </Card>
        )}

        <div className="grid items-start gap-6 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
          <Card aria-labelledby="fleet-title">
            <CardHeader>
              <CardTitle id="fleet-title">Fleet</CardTitle>
              <MoreLink to={operationsPath("map")}>Open the fleet map</MoreLink>
            </CardHeader>
            <Answer query={fleet} what="the riders" lines={6}>
              {({ riders }) => (
                <CardContent>
                  <MapPanel
                    label="Preview of the fleet map"
                    hasVisibleList={false}
                    points={createFleetPoints({
                      riders,
                      orders: activeOrders.data?.orders ?? [],
                      restaurants: restaurants.data ?? [],
                      nameOf,
                      isStale: freshness.isStale,
                    })}
                  />
                </CardContent>
              )}
            </Answer>
          </Card>
          <SystemStatusPanel />
        </div>

        <Card aria-labelledby="activity-title">
          <CardHeader>
            <CardTitle id="activity-title">Recent activity</CardTitle>
            <MoreLink to={operationsPath("activity")}>Show everything</MoreLink>
          </CardHeader>
          <Answer query={activity} what="the activity" lines={5}>
            {({ entries }) =>
              entries.length ? <ActivityList entries={entries} /> : <FirstSteps />
            }
          </Answer>
        </Card>
      </div>
    </>
  );
}

/** Start page of the control center: how the visitor's demonstration is doing right now. */
export function OperationsOverviewPage() {
  return (
    <OperationsPage
      title={operationsPortal.name}
      description={operationsPortal.summary}
      guide="overview"
    >
      <OverviewContent />
    </OperationsPage>
  );
}
