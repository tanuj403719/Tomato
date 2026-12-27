import { useEffect, useRef, useState, type SyntheticEvent } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/field";
import { REJECTION_REASONS } from "@/features/orders/orderStatus";
import { shortId } from "@/lib/format";
import type { RejectionReason } from "@/types/api";

interface RejectOrderProps {
  orderId: string;
  /** True while a request about this order is running, or if it is too late. */
  isLocked: boolean;
  /** True while the rejection itself is on its way. */
  isPending: boolean;
  onReject: (reason: RejectionReason) => void;
}

/**
 * The button "Reject order", and the question that follows it.
 *
 * A rejection cannot be taken back, so one click is not enough: the restaurant has to say why, and
 * the customer gets to read it.
 */
export function RejectOrder({
  orderId,
  isLocked,
  isPending,
  onReject,
}: RejectOrderProps) {
  const [isAsking, setIsAsking] = useState(false);
  const [reason, setReason] = useState<RejectionReason | "">("");
  const [error, setError] = useState<string>();
  const form = useRef<HTMLFormElement>(null);

  // The question appears where the button was, so the keyboard focus has to move into it.
  useEffect(() => {
    if (isAsking) form.current?.querySelector("select")?.focus();
  }, [isAsking]);

  if (!isAsking) {
    return (
      <Button
        variant="outline"
        disabled={isLocked}
        onClick={() => setIsAsking(true)}
        className="w-full"
      >
        Reject order <span className="sr-only">{shortId(orderId)}</span>
      </Button>
    );
  }

  /** Sends the rejection, if a reason was chosen. */
  function submit(event: SyntheticEvent) {
    event.preventDefault();
    if (isLocked) return;
    if (!reason) return setError("Choose a reason.");
    onReject(reason);
  }

  return (
    <form
      ref={form}
      noValidate
      onSubmit={submit}
      aria-label={`Reject order ${shortId(orderId)}`}
      className="space-y-3 rounded-md border p-3"
    >
      <SelectField
        label="Why do you reject it?"
        hint="The customer reads this and gets the money back."
        error={error}
        value={reason}
        onChange={(event) => {
          setReason(event.target.value as RejectionReason);
          setError(undefined);
        }}
      >
        <option value="" disabled>
          Choose a reason
        </option>
        {Object.entries(REJECTION_REASONS).map(([value, label]) => (
          <option key={value} value={value}>
            {label}
          </option>
        ))}
      </SelectField>
      <div className="flex flex-wrap gap-2">
        <Button type="submit" size="sm" disabled={isLocked}>
          {isPending ? "Rejecting…" : "Reject and refund"}
        </Button>
        <Button
          variant="outline"
          size="sm"
          disabled={isPending}
          onClick={() => setIsAsking(false)}
        >
          Keep the order
        </Button>
      </div>
    </form>
  );
}
