import { StatusShape, StatusIndicator } from "@/components/common/StatusIndicator";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { describeRefundStep } from "@/features/operations/operationsTexts";
import { PAYMENT_STATUS } from "@/features/orders/orderStatus";
import { formatDateTime } from "@/lib/format";
import type { PaymentStatus } from "@/types/api";
import type { RefundTrace } from "@/types/operations";

/**
 * The refund of a cancelled order, with every step that is stored about it.
 *
 * "Refunded" appears only after the payment system has confirmed it. A failed attempt stays in the
 * list for ever, so nobody has to guess why a refund took longer.
 */
export function RefundPanel({
  refund: { failures, next_attempt_at, last_error, steps },
  paymentStatus,
}: {
  refund: RefundTrace;
  paymentStatus: PaymentStatus;
}) {
  const { tone, label } = PAYMENT_STATUS[paymentStatus];
  return (
    <Card aria-labelledby="refund-title">
      <CardHeader>
        <CardTitle id="refund-title">Refund</CardTitle>
        <StatusIndicator tone={tone}>{label}</StatusIndicator>
      </CardHeader>
      <CardContent className="space-y-4 text-sm">
        <ol aria-label="Steps of the refund, oldest first" className="space-y-2">
          {steps.map(({ type, occurred_at, detail }, index) => {
            const step = describeRefundStep(type, detail);
            return (
              <li key={index} className="flex items-start gap-2">
                <StatusShape tone={step.tone} className="mt-[0.3rem]" />
                <span>
                  <span className="font-medium">{step.label}</span>{" "}
                  <time
                    dateTime={occurred_at}
                    className="text-muted-foreground tabular-nums"
                  >
                    {formatDateTime(occurred_at)}
                  </time>
                  {step.detail && (
                    <span className="block text-muted-foreground">{step.detail}</span>
                  )}
                </span>
              </li>
            );
          })}
        </ol>
        {next_attempt_at && failures > 0 && (
          <p>
            Next attempt at{" "}
            <span className="tabular-nums">{formatDateTime(next_attempt_at)}</span>.
            {last_error && ` Last problem: ${last_error}.`}
          </p>
        )}
        <p className="text-muted-foreground">
          The cancellation and the request for the refund were stored in one transaction,
          so no cancelled order can be forgotten. The ID of the refund is sent with every
          attempt. The payment system therefore gives the money back only once, however
          often it is asked.
        </p>
      </CardContent>
    </Card>
  );
}
