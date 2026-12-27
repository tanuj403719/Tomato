import { cn } from "cn";
import { Activity as ActivityIcon } from "lucide-react";
import { EmptyState } from "@/components/common/EmptyState";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { SelectField } from "@/components/ui/field";
import { ActivityList } from "@/features/operations/ActivityList";
import {
  ACTIVITY_GROUPS,
  ACTIVITY_SINGLES,
  findOption,
} from "@/features/operations/filters";
import { MAX_ORDERS_ON_MAP } from "@/features/operations/fleetPoints";
import { Answer, FreshnessBar, OperationsPage, Pager } from "@/features/operations/parts";
import { Pipeline } from "@/features/operations/Pipeline";
import { operationsSections } from "@/features/operations/sections";
import { useFilterParams } from "@/features/operations/useFilterParams";
import {
  useActivity,
  useCursorPages,
  useFreshness,
  useOperationsOrders,
  useOverview,
  useWorkers,
} from "@/features/operations/useOperations";
import { ORDER_STATUS } from "@/features/orders/orderStatus";
import { shortId } from "@/lib/format";

/** Entries per page. */
const PAGE_SIZE = 20;
/** Form of an order ID. Everybody can write anything else into the address. */
const UUID = /^[0-9a-f-]{36}$/i;

/** Lets the visitor choose one of the newest orders. */
function OrderFilter({
  orderId,
  onChange,
}: {
  orderId: string | null;
  onChange: (orderId: string) => void;
}) {
  const { data } = useOperationsOrders(
    { statuses: [], dispatchStatuses: [] },
    { cursor: null, limit: MAX_ORDERS_ON_MAP },
  );
  const orders = data?.orders ?? [];
  // A link can lead to an older order, which must not disappear from the list.
  const isMissing = orderId !== null && !orders.some(({ id }) => id === orderId);
  return (
    <SelectField
      label="Order"
      className="w-full sm:w-64"
      value={orderId ?? ""}
      onChange={(event) => onChange(event.target.value)}
    >
      <option value="">All orders</option>
      {isMissing && <option value={orderId}>{shortId(orderId)}</option>}
      {orders.map(({ id, status }) => (
        <option key={id} value={id}>
          {shortId(id)}, {ORDER_STATUS[status].label.toLowerCase()}
        </option>
      ))}
    </SelectField>
  );
}

/** The timeline with its filters. */
function Timeline() {
  const [params, setParam] = useFilterParams();
  const kind = findOption([...ACTIVITY_GROUPS, ...ACTIVITY_SINGLES], params.get("show"));
  const wanted = params.get("order");
  const orderId = wanted && UUID.test(wanted) ? wanted : null;
  const pages = useCursorPages(`${kind.id} ${orderId}`);
  const query = useActivity(
    { kinds: kind.values, orderId },
    { cursor: pages.cursor, limit: PAGE_SIZE },
  );
  const freshness = useFreshness([query]);
  const isFiltered = kind.values.length > 0 || orderId !== null;

  return (
    <Card aria-labelledby="timeline-title">
      <CardHeader>
        <CardTitle id="timeline-title">Timeline</CardTitle>
      </CardHeader>
      <div className="flex flex-wrap gap-4 border-b px-5 py-4">
        <SelectField
          label="Show"
          className="w-full sm:w-72"
          value={kind.id}
          onChange={(event) => setParam("show", event.target.value)}
        >
          {ACTIVITY_GROUPS.map(({ id, label }) => (
            <option key={id} value={id}>
              {label}
            </option>
          ))}
          <optgroup label="Only one kind">
            {ACTIVITY_SINGLES.map(({ id, label }) => (
              <option key={id} value={id}>
                {label}
              </option>
            ))}
          </optgroup>
        </SelectField>
        <OrderFilter orderId={orderId} onChange={(id) => setParam("order", id)} />
      </div>
      <div className="px-5 pt-4">
        <FreshnessBar freshness={freshness} />
      </div>
      <Answer query={query} what="the timeline" lines={8}>
        {({ entries, next_cursor, max_orders }) => (
          <div
            aria-busy={query.isPlaceholderData}
            className={cn(
              "border-t transition-opacity",
              query.isPlaceholderData && "opacity-50",
            )}
          >
            {entries.length ? (
              <ActivityList entries={entries} />
            ) : (
              <EmptyState
                icon={ActivityIcon}
                title={
                  isFiltered ? "Nothing matches the filter" : "Nothing has happened yet"
                }
              >
                {isFiltered
                  ? "Choose “Everything” and “All orders” to see the whole timeline."
                  : "The first entry appears as soon as the customer places an order."}
              </EmptyState>
            )}
            <Pager
              pages={pages}
              nextCursor={next_cursor}
              isLoading={query.isPlaceholderData}
            />
            <p className="border-t px-5 py-3 text-sm text-muted-foreground">
              Every entry is a record in PostgreSQL. The timeline covers the newest{" "}
              {max_orders} orders of this demo.
            </p>
          </div>
        )}
      </Answer>
    </Card>
  );
}

/** The way of the events, and below it the timeline. */
function ActivityContent() {
  const overview = useOverview();
  const workers = useWorkers();
  /** Finds the state of a worker. An error means that nobody knows. */
  const stateOf = (type: "outbox-publisher" | "dispatch-worker") =>
    workers.error
      ? "UNKNOWN"
      : workers.data?.workers.find((worker) => worker.type === type)?.state;
  return (
    <div className="space-y-6">
      {overview.data ? (
        <Pipeline
          overview={overview.data}
          publisher={stateOf("outbox-publisher")}
          dispatcher={stateOf("dispatch-worker")}
        />
      ) : (
        <Card>
          <Answer query={overview} what="the numbers">
            {() => null}
          </Answer>
        </Card>
      )}
      <Timeline />
    </div>
  );
}

/** Page that shows what has happened, and in which part of the system. */
export function ActivityPage() {
  const { title, description } = operationsSections.activity;
  return (
    <OperationsPage title={title} description={description} guide="activity">
      <ActivityContent />
    </OperationsPage>
  );
}
