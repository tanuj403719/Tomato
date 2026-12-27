import { Notice } from "@/components/common/Notice";
import { StatusIndicator } from "@/components/common/StatusIndicator";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { awaitsAcceptance, PAYMENT_STATUS } from "@/features/orders/orderStatus";
import { useSimulatePayment } from "@/features/orders/useOrders";
import { AcceptanceCountdown } from "@/features/orders/AcceptanceCountdown";
import type { Actor } from "@/features/session/actor";
import { formatDateTime, formatMoney } from "@/lib/format";
import type { Order } from "@/types/api";

/**
 * The payment of an order: pending, being processed, successful or failed, and later the refund if
 * the order was cancelled.
 *
 * What is shown as paid or refunded always comes from the backend. A successful click alone means
 * nothing.
 */
export function PaymentPanel({ order, customer }: { order: Order; customer: Actor }) {
  const { mutate, isPending, error } = useSimulatePayment(customer);
  const isPayable = order.payment_status === "PENDING" && order.status === "PLACED";
  const { tone, label } = PAYMENT_STATUS[order.payment_status];

  return (
    <Card aria-labelledby="payment-title">
      <CardHeader>
        <CardTitle id="payment-title">Payment</CardTitle>
        <Badge>Simulated</Badge>
      </CardHeader>
      <CardContent className="space-y-4">
        <div role="status">
          {isPending ? (
            <StatusIndicator tone="loading">Processing the payment</StatusIndicator>
          ) : (
            <StatusIndicator tone={tone}>{label}</StatusIndicator>
          )}
          {order.paid_at && (
            <p className="mt-1 text-sm text-muted-foreground">
              {formatMoney(order.total)} paid on {formatDateTime(order.paid_at)}
            </p>
          )}
          {order.refunded_at && (
            <p className="mt-1 text-sm text-muted-foreground">
              {formatMoney(order.total)} refunded on {formatDateTime(order.refunded_at)}
            </p>
          )}
        </div>
        {awaitsAcceptance(order) && order.acceptance_deadline && (
          <div className="space-y-2">
            <AcceptanceCountdown order={order} label="Time for the restaurant" />
            <p className="text-sm text-muted-foreground">
              If the restaurant does not accept your order in this time, it is cancelled
              and you get your money back.
            </p>
          </div>
        )}
        {isPayable && (
          <>
            {error && !isPending && (
              <Notice tone="down">
                <p className="font-medium">The payment was not confirmed.</p>
                <p>{error.message} You can try again. You never pay twice.</p>
              </Notice>
            )}
            <Button
              disabled={isPending}
              onClick={() => mutate(order.id)}
              className="w-full sm:w-auto"
            >
              {error ? "Try again: pay" : "Pay"} {formatMoney(order.total)}
            </Button>
            <p className="text-sm text-muted-foreground">
              No real money moves. The server signs a payment event and checks it exactly
              like one from a real payment provider.
            </p>
          </>
        )}
      </CardContent>
    </Card>
  );
}
