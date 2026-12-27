import { ArrowLeft, BellRing } from "lucide-react";
import type { ReactNode } from "react";
import { Link, useParams } from "react-router";
import { EmptyState } from "@/components/common/EmptyState";
import { Fact, FactList, FullId } from "@/components/common/FactList";
import { StatusIndicator } from "@/components/common/StatusIndicator";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Cell, ColumnHeader, RowHeader, Table } from "@/components/ui/table";
import { AcceptanceCountdown } from "@/features/orders/AcceptanceCountdown";
import { OrderTimeline } from "@/features/orders/OrderTimeline";
import {
  awaitsAcceptance,
  canChange,
  describeDispatch,
  PAYMENT_STATUS,
  REJECTION_REASONS,
} from "@/features/orders/orderStatus";
import { OFFER_STATUS, STAGES } from "@/features/operations/operationsTexts";
import { Answer, FreshnessBar, OperationsPage } from "@/features/operations/parts";
import { RefundPanel } from "@/features/operations/RefundPanel";
import { operationsPath } from "@/features/operations/sections";
import { useActorName } from "@/features/operations/useActorName";
import { useFreshness, useOrderTrace } from "@/features/operations/useOperations";
import { useRiderName } from "@/features/operations/useRiderName";
import { useSecondsLeft } from "@/hooks/useSecondsLeft";
import { formatDateTime, formatTime, shortId } from "@/lib/format";
import type { OfferTrace, OrderTrace } from "@/types/operations";

/** A moment, or what it means that there is none. */
function Moment({ at, otherwise }: { at: string | null; otherwise: string }) {
  if (!at) return <span className="font-normal text-muted-foreground">{otherwise}</span>;
  return (
    <time dateTime={at} className="tabular-nums">
      {formatDateTime(at)}
    </time>
  );
}

/** One station between the kitchen and the riders. */
function Station({ name, children }: { name: string; children: ReactNode }) {
  return (
    <section aria-label={name} className="border-t-3 border-foreground pt-3">
      <h3 className="text-lg font-semibold">{name}</h3>
      <FactList>{children}</FactList>
    </section>
  );
}

/**
 * How the news "the food is ready" travels: outbox, Redis Stream, dispatch worker. Every time is
 * stored in the database.
 */
function DispatchPath({
  order,
  event,
  search,
}: Pick<OrderTrace, "order" | "event" | "search">) {
  return (
    <Card aria-labelledby="path-title">
      <CardHeader>
        <CardTitle id="path-title">Way to the dispatch worker</CardTitle>
      </CardHeader>
      {event ? (
        <CardContent className="grid gap-6 md:grid-cols-3">
          <Station name={STAGES.outbox}>
            <Fact name="Event written">
              <Moment at={event.created_at} otherwise="Not yet" />
            </Fact>
            <Fact name="Attempts to send it">{event.attempts}</Fact>
            {event.last_error && <Fact name="Last problem">{event.last_error}</Fact>}
          </Station>
          <Station name={STAGES.stream}>
            <Fact name="Confirmed by Redis">
              <Moment
                at={event.published_at}
                otherwise={event.rejected_at ? "Rejected" : "Not yet"}
              />
            </Fact>
          </Station>
          <Station name={STAGES.worker}>
            <Fact name="Search started">
              <Moment at={search?.created_at ?? null} otherwise="Not yet" />
            </Fact>
            {search && (
              <>
                <Fact name="Rounds of offers">{search.offer_rounds}</Fact>
                {search.failures > 0 && (
                  <Fact name="Technical failures in a row">{search.failures}</Fact>
                )}
                {search.last_error && (
                  <Fact name="Last problem">{search.last_error}</Fact>
                )}
                <Fact name="Search finished">
                  <Moment at={search.finished_at} otherwise="Still searching" />
                </Fact>
              </>
            )}
          </Station>
        </CardContent>
      ) : (
        <p className="p-5 text-sm text-muted-foreground">
          {order.status === "CANCELLED"
            ? "The order was cancelled before the food was ready. So there never was an event, and dispatch does not know this order."
            : "The search for a rider begins when the restaurant marks the food as ready. Until then, there is no event."}
        </p>
      )}
    </Card>
  );
}

/** One question to a rider. */
function OfferRow({ offer, riderName }: { offer: OfferTrace; riderName: string }) {
  const secondsLeft = useSecondsLeft(offer.expires_at)!;
  const isOpen = offer.status === "PENDING";
  // An overdue offer stays PENDING in the database until a worker closes it.
  const { tone, label } =
    isOpen && secondsLeft <= 0
      ? { tone: "unknown" as const, label: "Time is over" }
      : OFFER_STATUS[offer.status];
  return (
    <tr>
      <RowHeader className="whitespace-nowrap">{riderName}</RowHeader>
      <Cell className="whitespace-nowrap">
        <StatusIndicator tone={tone} className="font-normal">
          {label}
          {isOpen && secondsLeft > 0 && (
            <span className="tabular-nums">, {secondsLeft} s left</span>
          )}
        </StatusIndicator>
      </Cell>
      <Cell className="tabular-nums">{formatTime(offer.offered_at)}</Cell>
      <Cell className="tabular-nums">{formatTime(offer.expires_at)}</Cell>
      <Cell className="tabular-nums">
        {offer.responded_at ? formatTime(offer.responded_at) : "–"}
      </Cell>
    </tr>
  );
}

/** Everybody who was asked, and what they said. */
function OfferTable({ offers }: { offers: OfferTrace[] }) {
  const nameOf = useRiderName();
  return (
    <Card aria-labelledby="offers-title">
      <CardHeader>
        <CardTitle id="offers-title">Offers</CardTitle>
      </CardHeader>
      {offers.length ? (
        <Table label="Offers for this order, oldest first">
          <thead>
            <tr>
              {["Rider", "Result", "Sent", "Valid until", "Answered"].map((name) => (
                <ColumnHeader key={name}>{name}</ColumnHeader>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y">
            {offers.map((offer) => (
              <OfferRow key={offer.id} offer={offer} riderName={nameOf(offer.rider_id)} />
            ))}
          </tbody>
        </Table>
      ) : (
        <EmptyState icon={BellRing} title="Nobody was asked yet">
          Offers go to online riders near the restaurant as soon as the food is ready.
        </EmptyState>
      )}
    </Card>
  );
}

/** Everything that is stored about one order. */
function OrderDetails({
  trace: { order, history, event, search, offers, refund },
}: {
  trace: OrderTrace;
}) {
  const nameOf = useActorName();
  const riderName = useRiderName();
  const payment = PAYMENT_STATUS[order.payment_status];
  const dispatch = describeDispatch(order);
  return (
    <div className="space-y-6">
      <div className="grid items-start gap-6 lg:grid-cols-2">
        <Card aria-labelledby="progress-title">
          <CardHeader>
            <CardTitle id="progress-title">Food</CardTitle>
          </CardHeader>
          <CardContent>
            <OrderTimeline
              status={order.status}
              times={Object.fromEntries(
                history.map(({ status, changed_at }) => [status, changed_at]),
              )}
            />
          </CardContent>
        </Card>
        <Card aria-labelledby="facts-title">
          <CardHeader>
            <CardTitle id="facts-title">Order {shortId(order.id)}</CardTitle>
            <Link
              to={`${operationsPath("activity")}?order=${order.id}`}
              className="rounded-sm text-sm font-medium underline decoration-border-strong underline-offset-4 hover:decoration-foreground"
            >
              Show in the timeline
            </Link>
          </CardHeader>
          {awaitsAcceptance(order) && (
            <div className="px-5 pt-4">
              <AcceptanceCountdown order={order} label="Time for the restaurant" />
            </div>
          )}
          <FactList className="px-5 py-1.5">
            <Fact name="Customer">{nameOf(order.customer_id)}</Fact>
            <Fact name="Restaurant">{nameOf(order.restaurant_id)}</Fact>
            <Fact name="Payment">
              <StatusIndicator tone={payment.tone}>{payment.label}</StatusIndicator>
            </Fact>
            <Fact name="Dispatch">
              <StatusIndicator tone={dispatch.tone}>{dispatch.label}</StatusIndicator>
            </Fact>
            <Fact name="Rider">{riderName(order.rider_id)}</Fact>
            <Fact name="Placed">
              <Moment at={order.created_at} otherwise="Unknown" />
            </Fact>
            <Fact name="Paid">
              <Moment at={order.paid_at} otherwise="Not yet" />
            </Fact>
            <Fact name="Accept until">
              <Moment
                at={order.acceptance_deadline}
                otherwise="Starts with the payment"
              />
            </Fact>
            {order.cancelled_at && (
              <>
                <Fact name="Cancelled">
                  <Moment at={order.cancelled_at} otherwise="No" />
                </Fact>
                <Fact name="Reason">
                  {order.cancellation_reason === "RESTAURANT_REJECTED"
                    ? `Rejected by the restaurant${
                        order.rejection_reason
                          ? `: ${REJECTION_REASONS[order.rejection_reason].toLowerCase()}`
                          : ""
                      }`
                    : "Not accepted in time"}
                </Fact>
              </>
            )}
            <Fact name="Last change">
              <Moment at={order.updated_at} otherwise="Unknown" />
            </Fact>
            <Fact name="Full order ID">
              <FullId>{order.id}</FullId>
            </Fact>
          </FactList>
        </Card>
      </div>
      {refund && <RefundPanel refund={refund} paymentStatus={order.payment_status} />}
      <DispatchPath order={order} event={event} search={search} />
      <OfferTable offers={offers} />
    </div>
  );
}

/** Loads one order and keeps it up to date while something can happen to it. */
function OrderContent({ orderId }: { orderId: string }) {
  const query = useOrderTrace(orderId);
  const freshness = useFreshness([query]);
  // Nothing is asked again after the end, so an old answer is no problem then.
  const isFinal = !!query.data && !canChange(query.data.order);
  return (
    <>
      <Link
        to={operationsPath("orders")}
        className="mb-5 inline-flex items-center gap-2 rounded-sm py-1 text-sm font-medium underline decoration-border-strong underline-offset-4 hover:decoration-foreground"
      >
        <ArrowLeft aria-hidden="true" className="size-4" />
        All orders
      </Link>
      {!isFinal && <FreshnessBar freshness={freshness} />}
      {query.data ? (
        <OrderDetails trace={query.data} />
      ) : (
        <Card>
          <Answer query={query} what="this order" lines={8}>
            {() => null}
          </Answer>
        </Card>
      )}
    </>
  );
}

/** Page of one order, as a dispatcher sees it: without address, price or any button. */
export function OperationsOrderPage() {
  const { orderId = "" } = useParams();
  return (
    <OperationsPage
      title="Order details"
      description="How this order travelled through the system, from the kitchen to its rider."
      guide="order"
    >
      <OrderContent key={orderId} orderId={orderId} />
    </OperationsPage>
  );
}
