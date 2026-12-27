import { cn } from "cn";
import { ClipboardList } from "lucide-react";
import { Link } from "react-router";
import { EmptyState } from "@/components/common/EmptyState";
import { StatusIndicator } from "@/components/common/StatusIndicator";
import { Card } from "@/components/ui/card";
import { SelectField } from "@/components/ui/field";
import { Cell, ColumnHeader, RowHeader, Table } from "@/components/ui/table";
import {
  awaitsAcceptance,
  describeDispatch,
  ORDER_STATUS,
  PAYMENT_STATUS,
} from "@/features/orders/orderStatus";
import {
  DISPATCH_FILTERS,
  findOption,
  STATUS_FILTERS,
} from "@/features/operations/filters";
import { Answer, FreshnessBar, OperationsPage, Pager } from "@/features/operations/parts";
import { operationsOrderPath, operationsSections } from "@/features/operations/sections";
import { useFilterParams } from "@/features/operations/useFilterParams";
import {
  useCursorPages,
  useFreshness,
  useOperationsOrders,
} from "@/features/operations/useOperations";
import { useActorName } from "@/features/operations/useActorName";
import { useSecondsLeft } from "@/hooks/useSecondsLeft";
import { formatCountdown, formatDateTime, formatTime, shortId } from "@/lib/format";
import type { OperationsOrder } from "@/types/operations";

/** Orders per page. */
const PAGE_SIZE = 15;

/** What else there is to say about the food: the deadline, or why the order was cancelled. */
function FoodDetail({ order }: { order: OperationsOrder }) {
  const secondsLeft = useSecondsLeft(
    awaitsAcceptance(order) ? order.acceptance_deadline : null,
  );
  const text =
    secondsLeft !== null
      ? secondsLeft > 0
        ? `${formatCountdown(secondsLeft)} to accept`
        : "Time is over"
      : order.cancellation_reason === "RESTAURANT_REJECTED"
        ? "By the restaurant"
        : order.cancellation_reason === "RESTAURANT_ACCEPTANCE_TIMEOUT"
          ? "Not accepted in time"
          : null;
  return (
    text && <span className="block pl-5 text-muted-foreground tabular-nums">{text}</span>
  );
}

/** One order. Food, money and dispatch are three separate things, so each has its own column. */
function OrderRow({
  order,
  nameOf,
}: {
  order: OperationsOrder;
  nameOf: (id: string) => string;
}) {
  const states = [
    ORDER_STATUS[order.status],
    PAYMENT_STATUS[order.payment_status],
    describeDispatch(order),
  ];
  return (
    <tr className="hover:bg-muted">
      <RowHeader>
        <Link
          to={operationsOrderPath(order.id)}
          className="rounded-sm underline decoration-border-strong underline-offset-4 hover:decoration-foreground"
        >
          {shortId(order.id)}
        </Link>
      </RowHeader>
      <Cell className="whitespace-nowrap">{nameOf(order.customer_id)}</Cell>
      <Cell className="whitespace-nowrap">{nameOf(order.restaurant_id)}</Cell>
      {states.map(({ tone, label }, index) => (
        <Cell key={index} className="whitespace-nowrap">
          <StatusIndicator tone={tone} className="font-normal">
            {label}
          </StatusIndicator>
          {index === 0 && <FoodDetail order={order} />}
        </Cell>
      ))}
      <Cell className="whitespace-nowrap">
        {order.rider_id ? nameOf(order.rider_id) : "–"}
      </Cell>
      {[order.created_at, order.updated_at].map((time, index) => (
        <Cell key={index} className="whitespace-nowrap tabular-nums">
          <time dateTime={time} title={formatDateTime(time)}>
            {formatTime(time)}
          </time>
        </Cell>
      ))}
    </tr>
  );
}

/** The table with its filters. */
function OrdersContent() {
  const [params, setParam] = useFilterParams();
  const status = findOption(STATUS_FILTERS, params.get("status"));
  const dispatch = findOption(DISPATCH_FILTERS, params.get("dispatch"));
  const pages = useCursorPages(`${status.id} ${dispatch.id}`);
  const query = useOperationsOrders(
    { statuses: status.values, dispatchStatuses: dispatch.values },
    { cursor: pages.cursor, limit: PAGE_SIZE },
  );
  const freshness = useFreshness([query]);
  const nameOf = useActorName();
  const isFiltered = status.values.length + dispatch.values.length > 0;

  return (
    <>
      <FreshnessBar freshness={freshness} />
      <Card aria-label="Orders">
        <div className="flex flex-wrap gap-4 border-b px-5 py-4">
          <SelectField
            label="Food status"
            className="w-full sm:w-60"
            value={status.id}
            onChange={(event) => setParam("status", event.target.value)}
          >
            {STATUS_FILTERS.map(({ id, label }) => (
              <option key={id} value={id}>
                {label}
              </option>
            ))}
          </SelectField>
          <SelectField
            label="Search for a rider"
            className="w-full sm:w-60"
            value={dispatch.id}
            onChange={(event) => setParam("dispatch", event.target.value)}
          >
            {DISPATCH_FILTERS.map(({ id, label }) => (
              <option key={id} value={id}>
                {label}
              </option>
            ))}
          </SelectField>
        </div>
        <Answer query={query} what="the orders" lines={6}>
          {({ orders, next_cursor }) => (
            // While another filter is loading, the old rows stay, but pale.
            <div
              aria-busy={query.isPlaceholderData}
              className={cn(
                "transition-opacity",
                query.isPlaceholderData && "opacity-50",
              )}
            >
              {orders.length ? (
                <Table label="Orders, newest first">
                  <thead>
                    <tr>
                      {[
                        "Order",
                        "Customer",
                        "Restaurant",
                        "Food",
                        "Payment",
                        "Dispatch",
                        "Rider",
                        "Placed",
                        "Last change",
                      ].map((name) => (
                        <ColumnHeader key={name}>{name}</ColumnHeader>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y">
                    {orders.map((order) => (
                      <OrderRow key={order.id} order={order} nameOf={nameOf} />
                    ))}
                  </tbody>
                </Table>
              ) : (
                <EmptyState
                  icon={ClipboardList}
                  title={isFiltered ? "No order matches the filter" : "No orders yet"}
                >
                  {isFiltered
                    ? "Choose “All” to see every order of this demo."
                    : "Orders appear here as soon as a customer has placed one."}
                </EmptyState>
              )}
              <Pager
                pages={pages}
                nextCursor={next_cursor}
                isLoading={query.isPlaceholderData}
              />
            </div>
          )}
        </Answer>
      </Card>
    </>
  );
}

/** Page with all orders of the demo. It is only for looking: nothing can be changed here. */
export function OperationsOrdersPage() {
  const { title, description } = operationsSections.orders;
  return (
    <OperationsPage title={title} description={description} guide="orders">
      <OrdersContent />
    </OperationsPage>
  );
}
