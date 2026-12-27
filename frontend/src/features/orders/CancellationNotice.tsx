import { Notice } from "@/components/common/Notice";
import { REJECTION_REASONS } from "@/features/orders/orderStatus";
import { formatDateTime, formatMoney } from "@/lib/format";
import type { Order } from "@/types/api";

/** Says why an order was cancelled. */
function describeReason({ cancellation_reason, rejection_reason }: Order): string {
  if (cancellation_reason === "RESTAURANT_REJECTED") {
    return `The restaurant rejected the order${
      rejection_reason ? `: ${REJECTION_REASONS[rejection_reason].toLowerCase()}` : ""
    }.`;
  }
  if (cancellation_reason === "RESTAURANT_ACCEPTANCE_TIMEOUT") {
    return "The restaurant did not accept the order in time.";
  }
  return "The order was cancelled.";
}

/**
 * Says where the money is. Only what the backend has confirmed: "refunded" appears when the refund
 * is stored, and not when it was only requested.
 */
function describeRefund({ payment_status, total, refunded_at }: Order): string {
  switch (payment_status) {
    case "REFUND_PENDING":
      return `The refund of ${formatMoney(total)} has been requested and is being processed.`;
    case "REFUNDED":
      return `${formatMoney(total)} was refunded${
        refunded_at ? ` on ${formatDateTime(refunded_at)}` : ""
      }.`;
    case "REFUND_FAILED":
      return `The refund of ${formatMoney(total)} has not worked yet. The money is not lost: somebody has to look at it.`;
    default:
      return "Nothing was paid, so nothing has to be refunded.";
  }
}

/** Why an order was cancelled, and what happens to the money. */
export function CancellationNotice({ order }: { order: Order }) {
  return (
    <Notice tone="unknown">
      <p className="font-medium">{describeReason(order)}</p>
      <p>{describeRefund(order)}</p>
      <p className="text-muted-foreground">No rider was or will be sent for it.</p>
    </Notice>
  );
}
