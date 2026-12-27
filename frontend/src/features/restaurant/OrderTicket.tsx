import type { ApiError } from "@/api/errors";
import { Fact, FactList, FullId } from "@/components/common/FactList";
import { StatusIndicator } from "@/components/common/StatusIndicator";
import { Button } from "@/components/ui/button";
import { AcceptanceCountdown } from "@/features/orders/AcceptanceCountdown";
import { CancellationNotice } from "@/features/orders/CancellationNotice";
import {
  awaitsAcceptance,
  describeDispatch,
  ORDER_STATUS,
  PAYMENT_STATUS,
} from "@/features/orders/orderStatus";
import { useRejectOrder, useUpdateOrderStatus } from "@/features/orders/useOrders";
import { findNextStep } from "@/features/restaurant/board";
import { RejectOrder } from "@/features/restaurant/RejectOrder";
import type { Actor } from "@/features/session/actor";
import { useSecondsLeft } from "@/hooks/useSecondsLeft";
import { formatDateTime, formatDuration, formatMoney, shortId } from "@/lib/format";
import type { Order } from "@/types/api";

interface OrderTicketProps {
  order: Order;
  restaurant: Actor;
  /** Current time, for the age of the order. */
  now: number;
  /** Called when the backend has confirmed a change. */
  onChanged: (order: Order) => void;
  /** Called when the backend refused a change, or did not answer. */
  onRefused: (error: ApiError, orderId: string) => void;
}

/** One order on the board, like a ticket in a kitchen: number, age, price and the next step. */
export function OrderTicket({
  order,
  restaurant,
  now,
  onChanged,
  onRefused,
}: OrderTicketProps) {
  const callbacks = {
    onSuccess: onChanged,
    onError: (error: ApiError, change: { orderId: string }) =>
      onRefused(error, change.orderId),
  };
  const update = useUpdateOrderStatus(restaurant, callbacks);
  const rejection = useRejectOrder(restaurant, callbacks);
  const isWaiting = awaitsAcceptance(order);
  const secondsLeft = useSecondsLeft(isWaiting ? order.acceptance_deadline : null);
  // Accepting and rejecting exclude each other, so one locks the other. After the deadline, the
  // backend refuses both, and cancels the order by itself a moment later.
  const isLocked =
    update.isPending || rejection.isPending || (secondsLeft !== null && secondsLeft <= 0);
  const step = findNextStep(order);
  const isFinished = order.status === "DELIVERED" || order.status === "CANCELLED";
  const dispatch = describeDispatch(order);
  const payment = PAYMENT_STATUS[order.payment_status];
  const status = ORDER_STATUS[order.status];

  return (
    <article
      aria-label={`Order ${shortId(order.id)}`}
      className="rounded-md border bg-card"
    >
      <div className="flex items-baseline justify-between gap-3 px-4 pt-3">
        <h4 className="text-xl font-semibold">{shortId(order.id)}</h4>
        <p className="font-medium tabular-nums">{formatMoney(order.total)}</p>
      </div>
      <p className="px-4 text-sm text-muted-foreground">
        {isFinished
          ? formatDateTime(order.created_at)
          : `${formatDuration(now - Date.parse(order.created_at))} ago`}
      </p>
      <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 px-4 text-sm">
        <dt className="text-muted-foreground">Order</dt>
        <dd>
          <StatusIndicator tone={status.tone}>{status.label}</StatusIndicator>
        </dd>
        <dt className="text-muted-foreground">Payment</dt>
        <dd>
          <StatusIndicator tone={payment.tone}>{payment.label}</StatusIndicator>
        </dd>
        <dt className="text-muted-foreground">Rider</dt>
        <dd>
          <StatusIndicator tone={dispatch.tone}>
            {dispatch.label}
            {order.rider_id && ` (${shortId(order.rider_id)})`}
          </StatusIndicator>
        </dd>
      </dl>
      {(step || order.status === "CANCELLED") && (
        <div className="space-y-3 px-4 pt-4">
          {order.status === "CANCELLED" && <CancellationNotice order={order} />}
          {isWaiting && <AcceptanceCountdown order={order} label="Time to accept" />}
          {step && (
            <Button
              disabled={isLocked}
              onClick={() => update.mutate({ orderId: order.id, status: step.status })}
              className="w-full"
            >
              {update.isPending ? step.pendingLabel : step.label}{" "}
              {/* Every ticket has the same button, so its name must say which order it means. */}
              <span className="sr-only">{shortId(order.id)}</span>
            </Button>
          )}
          {isWaiting && (
            <RejectOrder
              orderId={order.id}
              isLocked={isLocked}
              isPending={rejection.isPending}
              onReject={(reason) => rejection.mutate({ orderId: order.id, reason })}
            />
          )}
        </div>
      )}
      <details className="mt-3 border-t text-sm">
        <summary className="cursor-pointer px-4 py-2.5 font-medium text-muted-foreground hover:text-foreground">
          Details
        </summary>
        <FactList className="px-4 pb-1.5">
          <Fact name="Order ID">
            <FullId>{order.id}</FullId>
          </Fact>
          {order.rider_id && (
            <Fact name="Rider ID">
              <FullId>{order.rider_id}</FullId>
            </Fact>
          )}
          <Fact name="Created">{formatDateTime(order.created_at)}</Fact>
          {order.paid_at && <Fact name="Paid">{formatDateTime(order.paid_at)}</Fact>}
          {order.acceptance_deadline && (
            <Fact name="Accept until">{formatDateTime(order.acceptance_deadline)}</Fact>
          )}
          {order.cancelled_at && (
            <Fact name="Cancelled">{formatDateTime(order.cancelled_at)}</Fact>
          )}
          {order.refunded_at && (
            <Fact name="Refunded">{formatDateTime(order.refunded_at)}</Fact>
          )}
          <Fact name="Last updated">{formatDateTime(order.updated_at)}</Fact>
        </FactList>
      </details>
    </article>
  );
}
