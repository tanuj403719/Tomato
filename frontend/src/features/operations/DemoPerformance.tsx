import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Cell, ColumnHeader, RowHeader, Table } from "@/components/ui/table";
import { TIMINGS } from "@/features/operations/operationsTexts";
import { Answer, CapacityMeter, FreshnessBar } from "@/features/operations/parts";
import {
  POLL_MS,
  useDispatchTimings,
  useFleetState,
  useFreshness,
  useOverview,
} from "@/features/operations/useOperations";
import { ORDER_STATUS } from "@/features/orders/orderStatus";
import { formatDateTime, formatMilliseconds } from "@/lib/format";
import type { OrderStatus } from "@/types/api";
import type { DispatchTimings, Timing } from "@/types/operations";

/** The stages in the sequence in which an order passes them. */
const STATUSES = Object.keys(ORDER_STATUS) as OrderStatus[];

/**
 * How many orders are in each stage, as bars.
 *
 * All bars have one colour, because they show one thing: a number of orders. The number stands at
 * the end of each bar, so nobody has to estimate a length.
 */
function StatusChart({ counts }: { counts: Record<OrderStatus, number> }) {
  // At least 1, so an empty demo does not divide by zero.
  const largest = Math.max(1, ...Object.values(counts));
  return (
    <dl className="space-y-2 text-sm">
      {STATUSES.map((status) => (
        <div key={status} className="grid grid-cols-[8.5rem_1fr] items-center gap-3">
          <dt>{ORDER_STATUS[status].label}</dt>
          <dd className="flex items-center gap-2">
            <span
              aria-hidden="true"
              className="h-5 rounded-r-md bg-chart-2"
              // The number needs some room as well, also behind the longest bar.
              style={{ width: `${(counts[status] / largest) * 88}%` }}
            />
            <span className="font-medium">{counts[status]}</span>
          </dd>
        </div>
      ))}
    </dl>
  );
}

/** A duration, or a dash if there was no order for it. */
function Duration({ value }: { value: number | null }) {
  return (
    <Cell className="text-right whitespace-nowrap tabular-nums">
      {value === null ? "–" : formatMilliseconds(value)}
    </Cell>
  );
}

/** One measured stretch. */
function TimingRow({ name, count, shortest_ms, median_ms, longest_ms }: Timing) {
  return (
    <tr>
      <RowHeader>
        {TIMINGS[name].name}
        <span className="block font-normal text-muted-foreground">
          {TIMINGS[name].meaning}
        </span>
      </RowHeader>
      <Cell className="text-right tabular-nums">{count}</Cell>
      <Duration value={shortest_ms} />
      <Duration value={median_ms} />
      <Duration value={longest_ms} />
    </tr>
  );
}

/** How long the steps of the visitor's own orders took. */
function TimingTable({ timings }: { timings: DispatchTimings }) {
  return (
    <>
      <Table label="Durations in your demo">
        <thead>
          <tr>
            <ColumnHeader>What</ColumnHeader>
            {["Orders", "Shortest", "Median", "Longest"].map((name) => (
              <ColumnHeader key={name} className="text-right">
                {name}
              </ColumnHeader>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y">
          {timings.timings.map((timing) => (
            <TimingRow key={timing.name} {...timing} />
          ))}
        </tbody>
      </Table>
      <p className="border-t px-5 py-3 text-sm text-muted-foreground">
        {timings.first_order_at
          ? `From the newest ${timings.orders} orders since ${formatDateTime(timings.first_order_at)}. `
          : "There is no order yet. "}
        The median is the value in the middle. These are your own few orders and no load
        test, so there are no percentiles.
      </p>
    </>
  );
}

/** Everything that is measured in the running demo right now. */
export function DemoPerformance() {
  const timings = useDispatchTimings();
  const overview = useOverview();
  const fleet = useFleetState();
  const freshness = useFreshness([timings, overview, fleet], POLL_MS.timings);
  return (
    <>
      <FreshnessBar freshness={freshness} pollMs={POLL_MS.timings} />
      <div className="space-y-6">
        <Card aria-labelledby="timings-title">
          <CardHeader>
            <CardTitle id="timings-title">Speed of your orders</CardTitle>
            <Badge>Live, only your demo</Badge>
          </CardHeader>
          <Answer query={timings} what="the durations" lines={5}>
            {(data) => <TimingTable timings={data} />}
          </Answer>
        </Card>
        <div className="grid items-start gap-6 lg:grid-cols-2">
          <Card aria-labelledby="status-title">
            <CardHeader>
              <CardTitle id="status-title">Orders by food status</CardTitle>
              <Badge>Live</Badge>
            </CardHeader>
            <Answer query={overview} what="the orders" lines={6}>
              {({ orders }) => (
                <CardContent>
                  <StatusChart counts={orders.by_status} />
                </CardContent>
              )}
            </Answer>
          </Card>
          <Card aria-labelledby="capacity-title">
            <CardHeader>
              <CardTitle id="capacity-title">Places of the riders</CardTitle>
              <Badge>Live</Badge>
            </CardHeader>
            <Answer query={fleet} what="the riders" lines={6}>
              {({ riders }) => (
                <ul className="space-y-5 p-5">
                  {riders.map(({ id, name, active_orders, capacity }) => (
                    <li key={id}>
                      <p className="mb-1.5 text-sm font-medium">{name}</p>
                      <CapacityMeter used={active_orders} capacity={capacity} />
                    </li>
                  ))}
                </ul>
              )}
            </Answer>
          </Card>
        </div>
      </div>
    </>
  );
}
